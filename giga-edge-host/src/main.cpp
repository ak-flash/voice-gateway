// giga-edge-host: IPC v1 server for voice-gateway.
//
// Stand-in build (no SDK): speaks the real IPC v1 protocol and simulates graph A/B/C
// so voice-gateway and the agent can be developed and tested without models.
// Real SDK integration (pinned commit 2b6ffad3c4f07be7a1447f267c1e12009698c6eb) is
// described in giga-edge-host/README.md; the IPC/transport code below is shared.

#include "engine.h"

#include <arpa/inet.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <mutex>
#include <memory>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

#ifndef GIGAEDGE_WITH_SDK
std::unique_ptr<IHostEngine> CreateSdkEngine(const std::string&, const std::string&, const std::string&,
                                             const EngineCallbacks&) {
  return nullptr;
}
#endif

namespace {

constexpr uint8_t kFrameJson = 0x01;
constexpr uint8_t kFrameBinary = 0x02;
constexpr size_t kMaxJson = 64 * 1024;
constexpr size_t kMaxBinary = 256 * 1024;
constexpr int kProtocolVersion = 1;
#ifdef GIGAEDGE_WITH_SDK
constexpr const char* kHostVersion = "0.1.0-sdk";
#else
constexpr const char* kHostVersion = "0.1.0-standin";
#endif
constexpr double kPi = 3.14159265358979323846;

std::atomic<bool> g_stop{false};

void OnSignal(int) { g_stop.store(true); }

bool WriteAll(int fd, const uint8_t* data, size_t len) {
  size_t off = 0;
  while (off < len) {
    ssize_t n = ::write(fd, data + off, len - off);
    if (n < 0) {
      if (errno == EINTR) continue;
      if (errno == EPIPE || errno == ECONNRESET) return false;
      return false;
    }
    if (n == 0) return false;
    off += static_cast<size_t>(n);
  }
  return true;
}

// Read exactly len bytes; returns false on EOF/error/stop.
bool ReadAll(int fd, uint8_t* data, size_t len) {
  size_t off = 0;
  while (off < len) {
    if (g_stop.load()) return false;
    struct pollfd pfd{};
    pfd.fd = fd;
    pfd.events = POLLIN;
    int pr = ::poll(&pfd, 1, 200);
    if (pr < 0) {
      if (errno == EINTR) continue;
      return false;
    }
    if (pr == 0) continue;
    if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
      if (!(pfd.revents & POLLIN)) return false;
    }
    ssize_t n = ::read(fd, data + off, len - off);
    if (n < 0) {
      if (errno == EINTR) continue;
      return false;
    }
    if (n == 0) return false;
    off += static_cast<size_t>(n);
  }
  return true;
}

bool SendFrame(int fd, uint8_t kind, const std::string& payload) {
  std::string frame;
  frame.resize(5);
  frame[0] = static_cast<char>(kind);
  uint32_t len = static_cast<uint32_t>(payload.size());
  frame[1] = static_cast<char>((len >> 24) & 0xff);
  frame[2] = static_cast<char>((len >> 16) & 0xff);
  frame[3] = static_cast<char>((len >> 8) & 0xff);
  frame[4] = static_cast<char>(len & 0xff);
  frame.append(payload);
  return WriteAll(fd, reinterpret_cast<const uint8_t*>(frame.data()), frame.size());
}

bool SendJson(int fd, const std::string& json) { return SendFrame(fd, kFrameJson, json); }

bool ReadFrame(int fd, uint8_t& kind, std::string& payload) {
  uint8_t hdr[5];
  if (!ReadAll(fd, hdr, sizeof(hdr))) return false;
  kind = hdr[0];
  if (kind != kFrameJson && kind != kFrameBinary) return false;
  uint32_t len = (static_cast<uint32_t>(hdr[1]) << 24) | (static_cast<uint32_t>(hdr[2]) << 16) |
                 (static_cast<uint32_t>(hdr[3]) << 8) | static_cast<uint32_t>(hdr[4]);
  const uint32_t limit = kind == kFrameJson ? kMaxJson : kMaxBinary;
  if (len > limit) return false;
  payload.assign(len, '\0');
  if (len == 0) return true;
  return ReadAll(fd, reinterpret_cast<uint8_t*>(payload.data()), len);
}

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
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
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

void AppendUtf8(std::string& out, uint32_t cp) {
  if (cp <= 0x7f) {
    out += static_cast<char>(cp);
  } else if (cp <= 0x7ff) {
    out += static_cast<char>(0xc0 | (cp >> 6));
    out += static_cast<char>(0x80 | (cp & 0x3f));
  } else if (cp <= 0xffff) {
    out += static_cast<char>(0xe0 | (cp >> 12));
    out += static_cast<char>(0x80 | ((cp >> 6) & 0x3f));
    out += static_cast<char>(0x80 | (cp & 0x3f));
  } else {
    out += static_cast<char>(0xf0 | (cp >> 18));
    out += static_cast<char>(0x80 | ((cp >> 12) & 0x3f));
    out += static_cast<char>(0x80 | ((cp >> 6) & 0x3f));
    out += static_cast<char>(0x80 | (cp & 0x3f));
  }
}

// Minimal flat-JSON helpers: sufficient for IPC messages (string/number/bool fields).
std::optional<size_t> FindKeyValue(const std::string& j, const std::string& key) {
  const std::string needle = "\"" + key + "\"";
  size_t pos = 0;
  while ((pos = j.find(needle, pos)) != std::string::npos) {
    size_t i = pos + needle.size();
    while (i < j.size() && std::isspace(static_cast<unsigned char>(j[i]))) ++i;
    if (i < j.size() && j[i] == ':') {
      ++i;
      while (i < j.size() && std::isspace(static_cast<unsigned char>(j[i]))) ++i;
      return i;
    }
    pos += needle.size();
  }
  return std::nullopt;
}

std::optional<std::string> JsonGetString(const std::string& j, const std::string& key) {
  auto pos = FindKeyValue(j, key);
  if (!pos || *pos >= j.size() || j[*pos] != '"') return std::nullopt;
  size_t i = *pos + 1;
  std::string out;
  while (i < j.size()) {
    char c = j[i++];
    if (c == '"') return out;
    if (c != '\\') {
      out += c;
      continue;
    }
    if (i >= j.size()) return std::nullopt;
    char e = j[i++];
    switch (e) {
      case '"': out += '"'; break;
      case '\\': out += '\\'; break;
      case '/': out += '/'; break;
      case 'b': out += '\b'; break;
      case 'f': out += '\f'; break;
      case 'n': out += '\n'; break;
      case 'r': out += '\r'; break;
      case 't': out += '\t'; break;
      case 'u': {
        if (i + 4 > j.size()) return std::nullopt;
        uint32_t cp = 0;
        for (int k = 0; k < 4; ++k) {
          char h = j[i + k];
          cp <<= 4;
          if (h >= '0' && h <= '9') cp |= static_cast<uint32_t>(h - '0');
          else if (h >= 'a' && h <= 'f') cp |= static_cast<uint32_t>(h - 'a' + 10);
          else if (h >= 'A' && h <= 'F') cp |= static_cast<uint32_t>(h - 'A' + 10);
          else return std::nullopt;
        }
        i += 4;
        // Surrogate pair.
        if (cp >= 0xd800 && cp <= 0xdbff && i + 6 <= j.size() && j[i] == '\\' && j[i + 1] == 'u') {
          uint32_t lo = 0;
          bool ok = true;
          for (int k = 0; k < 4; ++k) {
            char h = j[i + 2 + k];
            lo <<= 4;
            if (h >= '0' && h <= '9') lo |= static_cast<uint32_t>(h - '0');
            else if (h >= 'a' && h <= 'f') lo |= static_cast<uint32_t>(h - 'a' + 10);
            else if (h >= 'A' && h <= 'F') lo |= static_cast<uint32_t>(h - 'A' + 10);
            else { ok = false; break; }
          }
          if (ok) {
            cp = 0x10000 + ((cp - 0xd800) << 10) + (lo - 0xdc00);
            i += 6;
          }
        }
        AppendUtf8(out, cp);
        break;
      }
      default: out += e; break;
    }
  }
  return std::nullopt;
}

std::optional<long long> JsonGetInt(const std::string& j, const std::string& key) {
  auto pos = FindKeyValue(j, key);
  if (!pos || *pos >= j.size()) return std::nullopt;
  size_t i = *pos;
  bool neg = false;
  if (j[i] == '-') { neg = true; ++i; }
  if (i >= j.size() || !std::isdigit(static_cast<unsigned char>(j[i]))) return std::nullopt;
  long long v = 0;
  while (i < j.size() && std::isdigit(static_cast<unsigned char>(j[i]))) {
    v = v * 10 + (j[i] - '0');
    ++i;
  }
  return neg ? -v : v;
}

std::optional<bool> JsonGetBool(const std::string& j, const std::string& key) {
  auto pos = FindKeyValue(j, key);
  if (!pos || *pos >= j.size()) return std::nullopt;
  if (j.compare(*pos, 4, "true") == 0) return true;
  if (j.compare(*pos, 5, "false") == 0) return false;
  return std::nullopt;
}

struct Host {
  int fd = -1;
  std::mutex write_mu;
  std::unique_ptr<IHostEngine> engine;
  bool audio_started = false;
  int audio_chunks = 0;
  int speech_chunks = 0;
  bool query_emitted = false;
  int sample_rate = 16000;
  std::set<std::string> cancelled;
  std::vector<std::string> client_errors;

  bool SendJsonSafe(const std::string& j) {
    std::lock_guard<std::mutex> lock(write_mu);
    return SendJson(fd, j);
  }

  bool SendBinarySafe(const std::string& payload) {
    std::lock_guard<std::mutex> lock(write_mu);
    return SendFrame(fd, kFrameBinary, payload);
  }

  void StartEngine(const std::string& models_dir, const std::string& ha_url, const std::string& ha_token) {
    EngineCallbacks cb;
    cb.send_json = [this](const std::string& j) { return SendJsonSafe(j); };
    cb.send_binary = [this](const std::string& payload) { return SendBinarySafe(payload); };
    cb.send_json_then_binary = [this](const std::string& j, const std::string& payload) {
      std::lock_guard<std::mutex> lock(write_mu);
      return SendJson(fd, j) && SendFrame(fd, kFrameBinary, payload);
    };
    engine = CreateSdkEngine(models_dir, ha_url, ha_token, cb);
    if (!engine) {
      throw std::runtime_error("host built without GigaEdge SDK (GIGAEDGE_USE_SDK=ON)");
    }
  }

  void SendError(const std::string& code, const std::string& message, const std::string& id = "") {
    std::string j = "{\"type\":\"error\",\"code\":\"" + JsonEscape(code) + "\",\"message\":\"" +
                    JsonEscape(message) + "\"";
    if (!id.empty()) j += ",\"id\":\"" + JsonEscape(id) + "\"";
    j += "}";
    SendJson(fd, j);
  }

  void SendSessionEvent(const std::string& event, const std::string& session_id = "s1") {
    SendJson(fd, "{\"type\":\"session_event\",\"event\":\"" + JsonEscape(event) +
                     "\",\"session_id\":\"" + JsonEscape(session_id) + "\"}");
  }

  void SendQueryText(const std::string& text, const std::string& session_id = "s1", bool wake = true) {
    SendJson(fd, "{\"type\":\"query_text\",\"text\":\"" + JsonEscape(text) + "\",\"session_id\":\"" +
                     JsonEscape(session_id) + "\",\"wake\":" + (wake ? "true" : "false") + "}");
  }

  void HandleTextRequest(const std::string& j) {
    auto id = JsonGetString(j, "id").value_or("ha-0");
    auto text = JsonGetString(j, "text").value_or("");
    const bool unknown = text.find("неизвестн") != std::string::npos ||
                         text.find("unknown") != std::string::npos;
    const std::string reply = unknown ? "Не понял команду, уточните" : ("Готово: " + text);
    SendJson(fd, "{\"type\":\"assistant_result\",\"id\":\"" + JsonEscape(id) + "\",\"text\":\"" +
                     JsonEscape(reply) + "\",\"tool_called\":" + (unknown ? "false" : "true") +
                     ",\"unknown_function\":" + (unknown ? "true" : "false") +
                     ",\"latency_ms\":1.0}");
  }

  void HandleTtsRequest(const std::string& j) {
    auto id = JsonGetString(j, "id").value_or("r-0");
    SendJson(fd, "{\"type\":\"tts_start\",\"id\":\"" + JsonEscape(id) +
                     "\",\"sample_rate\":24000,\"format\":\"f32le\"}");
    constexpr int kRate = 24000;
    constexpr int kChunk = 1600;  // ~66.7 ms at 24 kHz
    constexpr int kChunks = 4;
    std::vector<float> buf(kChunk);
    for (int c = 0; c < kChunks; ++c) {
      if (cancelled.count(id)) break;
      for (int i = 0; i < kChunk; ++i) {
        const double t = static_cast<double>(c * kChunk + i) / kRate;
        buf[static_cast<size_t>(i)] = static_cast<float>(0.1 * std::sin(2.0 * kPi * 440.0 * t));
      }
      const bool last = (c == kChunks - 1);
      std::string meta = "{\"type\":\"tts_audio\",\"id\":\"" + JsonEscape(id) +
                         "\",\"samples\":" + std::to_string(kChunk) +
                         ",\"is_last\":" + (last ? "true" : "false") + "}";
      if (!SendJson(fd, meta)) return;
      if (!SendFrame(fd, kFrameBinary,
                     std::string(reinterpret_cast<const char*>(buf.data()), buf.size() * sizeof(float)))) {
        return;
      }
    }
    if (!cancelled.count(id)) {
      SendJson(fd, "{\"type\":\"tts_end\",\"id\":\"" + JsonEscape(id) + "\"}");
    }
  }

  void HandleAudioBinary(const std::string& payload) {
    if (engine) {
      std::vector<float> samples(payload.size() / sizeof(float));
      if (!samples.empty()) {
        std::memcpy(samples.data(), payload.data(), samples.size() * sizeof(float));
      }
      engine->audio_chunk(std::move(samples), ++audio_chunks);
      return;
    }
    if (!audio_started) return;
    ++audio_chunks;
    if (payload.size() >= sizeof(float)) {
      float max_abs = 0.0f;
      const size_t n = payload.size() / sizeof(float);
      const char* p = payload.data();
      for (size_t i = 0; i < n; ++i) {
        float v = 0.0f;
        std::memcpy(&v, p + i * sizeof(float), sizeof(float));
        if (std::isfinite(v)) max_abs = std::max(max_abs, std::fabs(v));
      }
      if (max_abs > 0.01f) ++speech_chunks;
    }
    // Stand-in ASR: after ~0.5 s of non-silent audio emit one query per audio_start.
    if (!query_emitted && speech_chunks >= 10) {
      query_emitted = true;
      SendSessionEvent("STARTED");
      SendQueryText("пауза", "s1", true);
      SendSessionEvent("REPLY");
    }
  }

  void HandleJson(const std::string& j) {
    const std::string type = JsonGetString(j, "type").value_or("");
    if (type == "text_request") {
      if (engine) {
        engine->text_request(JsonGetString(j, "id").value_or("ha-0"),
                             JsonGetString(j, "text").value_or(""),
                             JsonGetBool(j, "follow_up").value_or(false),
                             JsonGetBool(j, "cancel").value_or(false),
                             JsonGetBool(j, "dialogue_reset").value_or(false),
                             JsonGetString(j, "gender").value_or(""));
      } else {
        HandleTextRequest(j);
      }
    } else if (type == "tts_request") {
      if (engine) {
        engine->tts_request(JsonGetString(j, "id").value_or("r-0"),
                            JsonGetString(j, "text").value_or(""),
                            JsonGetString(j, "voice").value_or(""));
      } else {
        HandleTtsRequest(j);
      }
    } else if (type == "audio_start") {
      audio_started = true;
      audio_chunks = 0;
      speech_chunks = 0;
      query_emitted = false;
      sample_rate = static_cast<int>(JsonGetInt(j, "rate").value_or(16000));
      const long long tick = JsonGetInt(j, "tick_ms").value_or(50);
      const long long channels = JsonGetInt(j, "channels").value_or(1);
      if (sample_rate != 16000 || tick != 50) {
        SendError("bad_audio_format", "ожидалось 16000 Гц и тик 50 мс");
      } else if (engine) {
        engine->audio_start(sample_rate, static_cast<int>(channels));
      }
    } else if (type == "audio_chunk") {
      // Followed by a binary float32 frame; handled when it arrives.
      const auto samples = JsonGetInt(j, "samples").value_or(0);
      if (samples != 800) SendError("bad_audio_chunk", "ожидалось 800 сэмплов");
    } else if (type == "audio_stop") {
      audio_started = false;
      if (engine) engine->audio_stop();
    } else if (type == "cancel") {
      auto id = JsonGetString(j, "id");
      if (engine) {
        engine->cancel(id.value_or(""));
      } else if (id && !id->empty()) {
        cancelled.insert(*id);
      } else {
        cancelled.insert("*");
      }
    } else if (type == "voice_played") {
      if (engine) engine->voice_played();
    } else if (type == "dialogue_reset") {
      if (engine) engine->dialogue_reset();
    } else if (type == "heartbeat") {
      // ok
    } else if (type == "hello") {
      SendError("unexpected_hello", "hello уже выполнен");
    } else {
      SendError("unknown_type", "неизвестный тип сообщения");
    }
  }
};

struct Args {
  std::string socket_path = "/run/voice-gateway/gigaedge.sock";
  std::string models_dir;
  std::string ha_url;
  bool standin = false;
};

bool Handshake(int fd, const std::string& mode) {
  uint8_t kind = 0;
  std::string payload;
  if (!ReadFrame(fd, kind, payload) || kind != kFrameJson) return false;
  const std::string type = JsonGetString(payload, "type").value_or("");
  const long long proto = JsonGetInt(payload, "protocol").value_or(0);
  if (type != "hello" || proto != kProtocolVersion) {
    SendJson(fd, "{\"type\":\"error\",\"code\":\"bad_handshake\",\"message\":\"ожидался hello protocol=1\"}");
    return false;
  }
  return SendJson(fd,
                  "{\"type\":\"hello_ack\",\"protocol\":1,"
                  "\"capabilities\":[\"asr\",\"ha\",\"tts\",\"ipc\",\"" + mode + "\"],"
                  "\"version\":\"" + std::string(kHostVersion) + "\"}");
}

void ServeClient(int cfd, const Args& args) {
  Host host;
  host.fd = cfd;
  const std::string mode = (args.standin || args.models_dir.empty()) ? "standin" : "sdk";
  if (!Handshake(cfd, mode)) return;
  if (mode == "sdk") {
    try {
      const char* token_env = std::getenv("GIGA_EDGE_HA_TOKEN");
      const std::string token = token_env ? token_env : "";
      host.StartEngine(args.models_dir, args.ha_url, token);
    } catch (const std::exception& e) {
      host.SendError("engine_init", e.what());
      return;
    }
  }
  while (!g_stop.load()) {
    uint8_t kind = 0;
    std::string payload;
    if (!ReadFrame(cfd, kind, payload)) break;
    if (kind == kFrameJson) {
      host.HandleJson(payload);
    } else {
      host.HandleAudioBinary(payload);
    }
  }
}

Args ParseArgs(int argc, char** argv) {
  Args a;
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    if (arg == "--socket" && i + 1 < argc) a.socket_path = argv[++i];
    else if (arg == "--models" && i + 1 < argc) a.models_dir = argv[++i];
    else if (arg == "--ha-url" && i + 1 < argc) a.ha_url = argv[++i];
    else if (arg == "--standin") a.standin = true;
    else if (arg == "--sdk") a.standin = false;
    else if (arg == "--version") { std::cout << kHostVersion << "\n"; std::exit(0); }
    else if (arg == "--help" || arg == "-h") {
      std::cout << "usage: giga-edge-host --socket <path> [--models <dir>] [--ha-url <url>] [--sdk|--standin]\n";
      std::exit(0);
    }
  }
  return a;
}

}  // namespace

int main(int argc, char** argv) {
  Args args = ParseArgs(argc, argv);
  ::signal(SIGINT, OnSignal);
  ::signal(SIGTERM, OnSignal);
  ::signal(SIGPIPE, SIG_IGN);

  std::error_code ec;
  const auto parent = std::filesystem::path(args.socket_path).parent_path();
  if (!parent.empty()) std::filesystem::create_directories(parent, ec);
  if (std::filesystem::exists(args.socket_path, ec)) std::filesystem::remove(args.socket_path, ec);

  int sfd = ::socket(AF_UNIX, SOCK_STREAM, 0);
  if (sfd < 0) {
    std::cerr << "[host] socket() failed: " << std::strerror(errno) << "\n";
    return 1;
  }
  struct sockaddr_un addr{};
  addr.sun_family = AF_UNIX;
  if (args.socket_path.size() >= sizeof(addr.sun_path)) {
    std::cerr << "[host] socket path too long: " << args.socket_path << "\n";
    ::close(sfd);
    return 1;
  }
  std::strncpy(addr.sun_path, args.socket_path.c_str(), sizeof(addr.sun_path) - 1);
  if (::bind(sfd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0) {
    std::cerr << "[host] bind(" << args.socket_path << ") failed: " << std::strerror(errno) << "\n";
    ::close(sfd);
    return 1;
  }
  ::chmod(args.socket_path.c_str(), 0660);
  if (::listen(sfd, 4) != 0) {
    std::cerr << "[host] listen() failed: " << std::strerror(errno) << "\n";
    ::close(sfd);
    return 1;
  }
  std::cerr << "[host] giga-edge-host " << kHostVersion << " listening on " << args.socket_path
            << " (standin=" << ((args.standin || args.models_dir.empty()) ? 1 : 0) << ")\n";
  const std::string mode = (args.standin || args.models_dir.empty()) ? "standin" : "sdk";
  std::cout << "{\"status\":\"ready\",\"socket\":\"" << JsonEscape(args.socket_path)
            << "\",\"mode\":\"" << mode << "\"}" << std::endl;

  while (!g_stop.load()) {
    struct pollfd pfd{};
    pfd.fd = sfd;
    pfd.events = POLLIN;
    int pr = ::poll(&pfd, 1, 200);
    if (pr <= 0) continue;
    int cfd = ::accept(sfd, nullptr, nullptr);
    if (cfd < 0) {
      if (errno == EINTR) continue;
      break;
    }
    ServeClient(cfd, args);
    ::close(cfd);
  }
  ::close(sfd);
  ::unlink(args.socket_path.c_str());
  return 0;
}
