#pragma once

#include <cstdint>
#include <functional>
#include <memory>
#include <string>
#include <vector>

struct EngineCallbacks {
  // Thread-safe callbacks into the IPC connection.
  std::function<bool(const std::string&)> send_json;
  std::function<bool(const std::string&)> send_binary;
  // Sends a JSON frame followed by its binary frame atomically (no interleaving with other callbacks).
  std::function<bool(const std::string&, const std::string&)> send_json_then_binary;
};

// Real GigaEdge SDK engine (graphs A/B/C). Compiled only with GIGAEDGE_USE_SDK=ON.
class IHostEngine {
 public:
  virtual ~IHostEngine() = default;
  virtual std::string mode() const = 0;
  virtual void audio_start(int rate, int channels) = 0;
  virtual void audio_chunk(std::vector<float> samples, uint32_t seq) = 0;
  virtual void audio_stop() = 0;
  virtual void text_request(const std::string& id, const std::string& text, bool follow_up,
                            bool cancel, bool dialogue_reset, const std::string& gender) = 0;
  virtual void tts_request(const std::string& id, const std::string& text, const std::string& voice) = 0;
  virtual void cancel(const std::string& id) = 0;
  virtual void voice_played() = 0;
  virtual void dialogue_reset() = 0;
};

// Returns nullptr when the binary was built without SDK support.
std::unique_ptr<IHostEngine> CreateSdkEngine(const std::string& models_dir, const std::string& ha_url,
                                             const std::string& ha_token, const EngineCallbacks& callbacks);
