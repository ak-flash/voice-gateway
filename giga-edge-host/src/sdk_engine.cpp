#include "engine.h"

#ifdef GIGAEDGE_WITH_SDK

#include "giga_edge/lib/model_layout/model_layout.h"
#include "giga_edge/lib/runtime_manager/runtime_manager.h"
#include "giga_edge/modules/assistant_core/contracts/session.h"
#include "giga_edge/modules/assistant_core/contracts/types.h"
#include "giga_edge/modules/mcp/capability.h"
#include "giga_edge/modules/mcp/connection.h"
#include "giga_edge/modules/mcp_http/http_connection.h"
#include "giga_edge/modules/personalization/capability.h"
#include "giga_edge/modules/personalization/environment.h"
#include "giga_edge/modules/tts/synthesized_audio.h"
#include "giga_edge/modules/web_transport_curl/curl_web_transport.h"
#include "giga_edge/nodes/registration.h"

#include <algorithm>
#include <any>
#include <atomic>
#include <chrono>
#include <cstring>
#include <deque>
#include <filesystem>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

using namespace giga_edge;

std::string JsonEscape(const std::string& s) {
  std::string out;
  out.reserve(s.size() + 8);
  for (unsigned char c : s) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if (c < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof(buf), "\\u%04x", c);
          out += buf;
        } else {
          out += static_cast<char>(c);
        }
    }
  }
  return out;
}

std::string Join(const std::vector<std::string>& names) {
  std::string out;
  for (const auto& n : names) out += (out.empty() ? "" : ", ") + n;
  return out;
}

constexpr int kTickMs = 50;
constexpr int kSamplesPerTick = 16000 * kTickMs / 1000;

RuntimePart CorePart(const std::filesystem::path& dir, std::string config = "config.yaml") {
  return RuntimePart{
    .id = "core",
    .data = ModelFileData{dir.string()},
    .versions = {{CORE_VERSION_NAME, {std::move(config)}}},
  };
}

struct PendingB {
  std::string id;
  std::string text;
  bool follow_up = false;
};

struct PendingC {
  std::string id;
  std::string text;
  std::string voice;
};

class SdkEngine final : public IHostEngine {
 public:
  SdkEngine(std::string models_dir, std::string ha_url, std::string ha_token, EngineCallbacks cb)
      : models_dir_(std::move(models_dir)),
        ha_url_(std::move(ha_url)),
        ha_token_(std::move(ha_token)),
        cb_(std::move(cb)) {
    EnsureNodesRegistered();
    InitGraphA();
    InitGraphB();
    InitGraphC();
  }

  ~SdkEngine() override {
    stop_.store(true);
    if (thread_b_.joinable()) thread_b_.join();
    if (thread_c_.joinable()) thread_c_.join();
    if (capability_) {
      capability_->OnConnectionRemoved("ha");
    }
    if (house_) house_->close();
    if (transport_) transport_->Shutdown();
    runtime_c_.reset();
    manager_c_.reset();
    runtime_b_.reset();
    manager_b_.reset();
    runtime_a_.reset();
    manager_a_.reset();
  }

  std::string mode() const override { return "sdk"; }

  void audio_start(int rate, int channels) override {
    if (rate != 16000 || channels != 1) {
      SendError("bad_audio_format", "ожидалось 16000 Гц моно");
      return;
    }
    audio_started_.store(true);
  }

  void audio_chunk(std::vector<float> samples, uint32_t) override {
    if (!audio_started_.load() || !runtime_a_) return;
    if (samples.size() != static_cast<size_t>(kSamplesPerTick)) {
      SendError("bad_audio_chunk", "ожидалось 800 сэмплов");
      return;
    }
    std::lock_guard lock(a_mu_);
    const int32_t chunk = ++chunk_a_;
    runtime_a_->Push<std::vector<float>>({}, "audio", std::move(samples), chunk);
    runtime_a_->Push<std::string>({}, "debug_text", std::string(), chunk);
    runtime_a_->Push<bool>({}, "manual_activation", false, chunk);
    runtime_a_->Push<bool>({}, "cancel_session", false, chunk);
    runtime_a_->Push<bool>({}, "dialogue_reset", false, chunk);
  }

  void audio_stop() override { audio_started_.store(false); }

  void text_request(const std::string& id, const std::string& text, bool follow_up,
                    bool cancel, bool dialogue_reset, const std::string& gender) override {
    std::lock_guard lock(b_mu_);
    if (!gender.empty()) gender_ = gender;
    queue_b_.push_back(PendingB{id, text, follow_up});
    if (cancel) pending_cancel_b_ = true;
    if (dialogue_reset) pending_reset_b_ = true;
  }

  void tts_request(const std::string& id, const std::string& text, const std::string& voice) override {
    // Graph C synthesizes one phrase at a time. Keep queued phrases here instead of
    // overwriting a single pending slot: streaming LLM segments often arrive faster
    // than one 50 ms tick, and pushing a new text while VITS is still finishing the
    // previous phrase hangs the graph (see docs/perf.md).
    std::lock_guard lock(c_mu_);
    queue_c_.push_back(PendingC{id, text, voice.empty() ? voice_c_ : voice});
  }

  void cancel(const std::string& id) override {
    {
      std::lock_guard lock(c_mu_);
      if (id.empty()) {
        queue_c_.clear();
        if (tts_busy_) {
          tts_cancelled_ = true;
          tts_id_.clear();
        }
      } else {
        queue_c_.erase(
          std::remove_if(queue_c_.begin(), queue_c_.end(), [&](const PendingC& q) { return q.id == id; }),
          queue_c_.end());
        if (id == tts_id_) {
          tts_cancelled_ = true;
          tts_id_.clear();
        }
      }
    }
    {
      std::lock_guard lock(b_mu_);
      if (id.empty()) {
        queue_b_.clear();
        if (b_active_) {
          active_cancelled_b_ = true;
          pending_cancel_b_ = true;
        }
      } else if (b_active_ && id == active_id_b_) {
        active_cancelled_b_ = true;
        pending_cancel_b_ = true;
      } else {
        queue_b_.erase(
          std::remove_if(queue_b_.begin(), queue_b_.end(), [&](const PendingB& q) { return q.id == id; }),
          queue_b_.end());
      }
    }
  }

  void voice_played() override {
    std::lock_guard lock(b_mu_);
    speech_synthesized_b_ = true;
  }

  void dialogue_reset() override {
    std::lock_guard lock(b_mu_);
    pending_reset_b_ = true;
  }

 private:
  bool SendJsonStr(const std::string& j) { return cb_.send_json && cb_.send_json(j); }

  void SendError(const std::string& code, const std::string& message) {
    SendJsonStr("{\"type\":\"error\",\"code\":\"" + JsonEscape(code) + "\",\"message\":\"" +
                JsonEscape(message) + "\"}");
  }

  void InitGraphA() {
    auto layout = ReadModelLayout(models_dir_);
    std::unordered_set<std::string> features = {"offline_assistant", "assistant_debug_text"};
    auto personalization = std::make_shared<PersonalizationEnvironment>();
    EnvironmentsMap envs;
    CreatePersonalizationEnvironmentProvider(personalization)->RegisterEnvironments(envs);
    manager_a_ = std::make_unique<RuntimeManager>(layout.core, layout.parts, std::move(envs), features);
    const auto persona = CreatePersonalizationCapability(*manager_a_, personalization);
    manager_a_->RegisterCapability<IPersonalizationCapability>(persona);
    persona->SetVoice("male");
    persona->SetPronoun(PersonalizationPronoun::FORMAL);
    if (const auto st = manager_a_->InitialUpdateState(); !st.inactive_versions.empty()) {
      std::vector<std::string> v(st.inactive_versions.begin(), st.inactive_versions.end());
      throw std::runtime_error("graph A versions failed to load: " + Join(v));
    }
    runtime_a_ = manager_a_->Model();
    const auto& names = runtime_a_->InputNames();
    const std::unordered_set<std::string> fed = {
      "audio", "debug_text", "manual_activation", "cancel_session", "dialogue_reset"};
    if (std::unordered_set<std::string>(names.begin(), names.end()) != fed) {
      throw std::runtime_error("graph A inputs (" + Join(names) + ") differ from expected");
    }
    runtime_a_->Subscribe<std::string>({}, "user_query_text", [this](const std::string& text, const std::any&) {
      if (text.empty()) return;
      SendJsonStr("{\"type\":\"query_text\",\"text\":\"" + JsonEscape(text) +
                  "\",\"session_id\":\"s1\",\"wake\":true}");
    });
    runtime_a_->Subscribe<AssistantSessionEvents>(
      {}, "assistant_session", [this](const AssistantSessionEvents& events, const std::any&) {
        for (const auto& ev : events) {
          const char* name = ev.kind == AssistantSessionEvent::Kind::STARTED ? "STARTED" : "REPLY";
          SendJsonStr(std::string("{\"type\":\"session_event\",\"event\":\"") + name +
                      "\",\"session_id\":\"s1\"}");
        }
      });
  }

  void InitGraphB() {
    const auto fc_dir = std::filesystem::path(models_dir_) / "function_calling" / "model";
    if (!std::filesystem::is_directory(fc_dir)) {
      throw std::runtime_error("no graph B model dir: " + fc_dir.string());
    }
    if (!std::filesystem::is_regular_file(fc_dir / "runtime.yaml")) {
      throw std::runtime_error("no graph B runtime config (run scripts/apply_overlay.py): " +
                               (fc_dir / "runtime.yaml").string());
    }
    manager_b_ = std::make_unique<RuntimeManager>(CorePart(fc_dir, "runtime.yaml"));
    if (const auto st = manager_b_->InitialUpdateState(); !st.inactive_versions.empty()) {
      std::vector<std::string> v(st.inactive_versions.begin(), st.inactive_versions.end());
      throw std::runtime_error("graph B versions failed to load: " + Join(v));
    }
    runtime_b_ = manager_b_->Model();
    const auto& names = runtime_b_->InputNames();
    const std::unordered_set<std::string> expected = {
      "text", "follow_up", "cancel", "dialogue_reset", "speech_synthesized", "gender", "pronoun"};
    if (std::unordered_set<std::string>(names.begin(), names.end()) != expected) {
      throw std::runtime_error("graph B inputs (" + Join(names) + ") differ from expected");
    }
    if (!ha_url_.empty() && !ha_token_.empty()) {
      transport_ = web_transport_curl::CreateCurlWebTransport(ha_url_);
      if (!transport_) throw std::runtime_error("web_transport_curl is not built");
      mcp_http::HttpConnectionOptions options;
      options.headers.emplace_back("Authorization", std::string("Bearer ") + ha_token_);
      house_ = mcp_http::CreateHttpConnection(transport_, std::move(options));
      if (!house_) {
        transport_->Shutdown();
        throw std::runtime_error("mcp_http is not built");
      }
      capability_ = mcp::CreateMcpCapability(*manager_b_);
      manager_b_->RegisterCapability<mcp::IMCPCapability>(capability_);
      capability_->OnConnectionAdded("ha", house_);
      const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
      while (capability_->GetServerIds().empty()) {
        if (std::chrono::steady_clock::now() > deadline) {
          throw std::runtime_error("Home Assistant did not answer: " + ha_url_);
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
      }
    }
    runtime_b_->Subscribe<AssistantResult>(
      {}, "assistant_result", [this](const AssistantResult& result, const std::any&) { OnAssistantResultB(result); });
    thread_b_ = std::thread([this] { TickLoopB(); });
  }

  void OnAssistantResultB(const AssistantResult& result) {
    // Graph B emits partial results every tick (empty, or with tool_calls for MCP hops).
    // Only the final answer without tool calls is the response to the active request;
    // tool_called remembers MCP hops seen earlier in the same turn.
    if (!result.is_final || !result.tool_calls.empty()) {
      if (!result.tool_calls.empty()) {
        std::lock_guard lock(b_mu_);
        if (b_active_) tool_called_b_ = true;
      }
      return;
    }
    std::string id;
    double ms = 0.0;
    bool deliver = false;
    bool tool_called = false;
    {
      std::lock_guard lock(b_mu_);
      if (!b_active_) return;
      b_active_ = false;
      active_id_b_.clear();
      speech_synthesized_b_ = false;
      tool_called = tool_called_b_ || !result.tool_calls.empty();
      tool_called_b_ = false;
      if (!queue_b_.empty()) {
        id = queue_b_.front().id;
        queue_b_.pop_front();
      }
      deliver = !active_cancelled_b_ && !id.empty();
      active_cancelled_b_ = false;
      ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - request_started_b_).count();
    }
    if (!deliver) return;
    std::string text = result.text;
    if (text.empty()) {
      text = result.status == AssistantStatus::ERROR && !result.error.empty() ? result.error : result.raw_text;
    }
    const bool unknown = result.status == AssistantStatus::ERROR && !tool_called;
    SendJsonStr("{\"type\":\"assistant_result\",\"id\":\"" + JsonEscape(id) + "\",\"text\":\"" +
                JsonEscape(text) + "\",\"tool_called\":" + (tool_called ? "true" : "false") +
                ",\"unknown_function\":" + (unknown ? "true" : "false") +
                ",\"latency_ms\":" + std::to_string(ms) + "}");
  }

  void InitGraphC() {
    const auto tts_dir = std::filesystem::path(models_dir_) / "tts" / "model";
    if (!std::filesystem::is_directory(tts_dir)) {
      throw std::runtime_error("no graph C model dir: " + tts_dir.string());
    }
    if (!std::filesystem::is_regular_file(tts_dir / "runtime.yaml")) {
      throw std::runtime_error("no graph C runtime config (run scripts/apply_overlay.py): " +
                               (tts_dir / "runtime.yaml").string());
    }
    manager_c_ = std::make_unique<RuntimeManager>(CorePart(tts_dir, "runtime.yaml"));
    if (const auto st = manager_c_->InitialUpdateState(); !st.inactive_versions.empty()) {
      std::vector<std::string> v(st.inactive_versions.begin(), st.inactive_versions.end());
      throw std::runtime_error("graph C versions failed to load: " + Join(v));
    }
    runtime_c_ = manager_c_->Model();
    runtime_c_->Subscribe<SynthesizedAudio>(
      {}, "audio", [this](const SynthesizedAudio& audio, const std::any&) { OnTtsAudio(audio); });
    thread_c_ = std::thread([this] { TickLoopC(); });
  }

  void TickLoopB() {
    const auto period = std::chrono::milliseconds(kTickMs);
    auto next = std::chrono::steady_clock::now();
    while (!stop_.load()) {
      std::string text;
      bool follow = false;
      bool cancel = false;
      bool reset = false;
      bool speech = false;
      std::string gender;
      {
        std::lock_guard lock(b_mu_);
        if (!b_active_ && !queue_b_.empty()) {
          b_active_ = true;
          active_id_b_ = queue_b_.front().id;
          active_cancelled_b_ = false;
          tool_called_b_ = false;
          text = queue_b_.front().text;
          follow = queue_b_.front().follow_up;
          request_started_b_ = std::chrono::steady_clock::now();
        }
        cancel = std::exchange(pending_cancel_b_, false);
        reset = std::exchange(pending_reset_b_, false);
        speech = std::exchange(speech_synthesized_b_, false);
        gender = gender_;
      }
      const int32_t chunk = ++chunk_b_;
      runtime_b_->Push<std::string>({}, "text", text, chunk);
      runtime_b_->Push<bool>({}, "follow_up", follow, chunk);
      runtime_b_->Push<bool>({}, "cancel", cancel, chunk);
      runtime_b_->Push<bool>({}, "dialogue_reset", reset, chunk);
      runtime_b_->Push<bool>({}, "speech_synthesized", speech, chunk);
      runtime_b_->Push<std::string>({}, "gender", gender, chunk);
      runtime_b_->Push<std::string>({}, "pronoun", std::string("formal"), chunk);
      next += period;
      std::this_thread::sleep_until(next);
    }
  }

  void TickLoopC() {
    const auto period = std::chrono::milliseconds(kTickMs);
    auto next = std::chrono::steady_clock::now();
    while (!stop_.load()) {
      std::string text;
      std::string voice;
      {
        std::lock_guard lock(c_mu_);
        if (!tts_busy_ && !queue_c_.empty()) {
          PendingC req = std::move(queue_c_.front());
          queue_c_.pop_front();
          tts_id_ = req.id;
          tts_busy_ = true;
          tts_started_ = false;
          tts_cancelled_ = false;
          voice_c_ = req.voice;
          text = std::move(req.text);
        }
        voice = voice_c_;
      }
      const int32_t chunk = ++chunk_c_;
      runtime_c_->Push<std::string>({}, "text", text, chunk);
      runtime_c_->Push<std::string>({}, "voice", voice, chunk);
      next += period;
      std::this_thread::sleep_until(next);
    }
  }

  void OnTtsAudio(const SynthesizedAudio& audio) {
    std::string id;
    bool send_start = false;
    {
      std::lock_guard lock(c_mu_);
      if (tts_cancelled_ || tts_id_.empty()) {
        // A cancelled phrase still runs to its final chunk inside VITS; release the
        // queue only then, so the next phrase cannot overlap the aborted synthesis.
        if (audio.is_last) {
          tts_busy_ = false;
          tts_cancelled_ = false;
        }
        return;
      }
      id = tts_id_;
      if (!tts_started_) {
        tts_started_ = true;
        send_start = true;
      }
    }
    const int rate = audio.sample_rate > 0 ? audio.sample_rate : 24000;
    if (send_start) {
      SendJsonStr("{\"type\":\"tts_start\",\"id\":\"" + JsonEscape(id) + "\",\"sample_rate\":" +
                  std::to_string(rate) + ",\"format\":\"f32le\"}");
    }
    if (!audio.samples.empty()) {
      const std::string meta = "{\"type\":\"tts_audio\",\"id\":\"" + JsonEscape(id) + "\",\"samples\":" +
                               std::to_string(audio.samples.size()) + ",\"is_last\":" +
                               (audio.is_last ? "true" : "false") + "}";
      std::string bytes(audio.samples.size() * sizeof(float), '\0');
      std::memcpy(bytes.data(), audio.samples.data(), bytes.size());
      if (cb_.send_json_then_binary) {
        cb_.send_json_then_binary(meta, bytes);
      } else {
        SendJsonStr(meta);
        if (cb_.send_binary) cb_.send_binary(bytes);
      }
    }
    if (audio.is_last) {
      SendJsonStr("{\"type\":\"tts_end\",\"id\":\"" + JsonEscape(id) + "\"}");
      std::lock_guard lock(c_mu_);
      tts_started_ = false;
      tts_id_.clear();
      tts_busy_ = false;
    }
  }

  std::string models_dir_;
  std::string ha_url_;
  std::string ha_token_;
  EngineCallbacks cb_;
  std::atomic<bool> stop_{false};
  std::atomic<bool> audio_started_{false};

  std::unique_ptr<RuntimeManager> manager_a_;
  std::shared_ptr<Runtime> runtime_a_;
  std::mutex a_mu_;
  int32_t chunk_a_ = 0;

  std::unique_ptr<RuntimeManager> manager_b_;
  std::shared_ptr<Runtime> runtime_b_;
  std::shared_ptr<web_transport_curl::CurlWebTransport> transport_;
  mcp::ConnectionPtr house_;
  std::shared_ptr<mcp::IMCPCapability> capability_;
  std::thread thread_b_;
  std::mutex b_mu_;
  int32_t chunk_b_ = 0;
  std::deque<PendingB> queue_b_;
  bool b_active_ = false;
  std::string active_id_b_;
  bool active_cancelled_b_ = false;
  bool tool_called_b_ = false;
  bool pending_cancel_b_ = false;
  bool pending_reset_b_ = false;
  bool speech_synthesized_b_ = false;
  std::string gender_ = "male";
  std::chrono::steady_clock::time_point request_started_b_{};

  std::unique_ptr<RuntimeManager> manager_c_;
  std::shared_ptr<Runtime> runtime_c_;
  std::thread thread_c_;
  std::mutex c_mu_;
  int32_t chunk_c_ = 0;
  std::string tts_id_;
  std::deque<PendingC> queue_c_;
  std::string voice_c_ = "voice_2";
  bool tts_busy_ = false;
  bool tts_started_ = false;
  bool tts_cancelled_ = false;
};

}  // namespace

std::unique_ptr<IHostEngine> CreateSdkEngine(const std::string& models_dir, const std::string& ha_url,
                                             const std::string& ha_token, const EngineCallbacks& callbacks) {
  return std::make_unique<SdkEngine>(models_dir, ha_url, ha_token, callbacks);
}

#endif
