#include "aime_aec.h"
#include "api/audio/audio_processing.h"
#include "api/scoped_refptr.h"

struct aime_aec {
  rtc::scoped_refptr<webrtc::AudioProcessing> apm;
  webrtc::StreamConfig cfg;
  int frame;
};

extern "C" aime_aec *aime_aec_create(int sample_rate, int noise_suppression) {
  auto *a = new aime_aec{webrtc::AudioProcessingBuilder().Create(), webrtc::StreamConfig(sample_rate, 1), sample_rate / 100};
  if (!a->apm) { delete a; return nullptr; }
  webrtc::AudioProcessing::Config c;
  c.echo_canceller.enabled = true;
  c.echo_canceller.mobile_mode = false;
  c.high_pass_filter.enabled = true;
  c.noise_suppression.enabled = noise_suppression != 0;
  c.noise_suppression.level = webrtc::AudioProcessing::Config::NoiseSuppression::kModerate;
  c.gain_controller1.enabled = false;
  c.gain_controller2.enabled = false;
  a->apm->ApplyConfig(c);
  a->apm->set_stream_delay_ms(0);
  return a;
}

extern "C" void aime_aec_render(aime_aec *a, const float *frame) {
  const float *src[1] = {frame};
  float tmp[960];
  float *dst[1] = {tmp};
  a->apm->ProcessReverseStream(src, a->cfg, a->cfg, dst);
}

extern "C" void aime_aec_capture(aime_aec *a, float *frame) {
  const float *src[1] = {frame};
  float *dst[1] = {frame};
  a->apm->set_stream_delay_ms(0);
  a->apm->ProcessStream(src, a->cfg, a->cfg, dst);
}

extern "C" int aime_aec_frame(const aime_aec *a) { return a->frame; }

extern "C" void aime_aec_destroy(aime_aec *a) { delete a; }
