// AIME 回声消除（WebRTC AudioProcessing 的 AEC3，BSD 许可，见 LICENSE-webrtc）的极简 C 接口。
// 只处理单声道 float [-1, 1]，每次 10 ms 一帧（16 kHz = 160 个样本）。
// render（对方 / 扬声器参考）和 capture（麦克风）可以在不同线程调用，APM 内部有锁。
#ifndef AIME_AEC_H
#define AIME_AEC_H
#ifdef __cplusplus
extern "C" {
#endif

typedef struct aime_aec aime_aec;

/// noise_suppression: 0 关，1 开（WebRTC NS，moderate）。
aime_aec *aime_aec_create(int sample_rate, int noise_suppression);
/// 参考信号（扬声器 / 对方那一路）一帧。
void aime_aec_render(aime_aec *a, const float *frame);
/// 麦克风一帧，原地写回消除后的结果。
void aime_aec_capture(aime_aec *a, float *frame);
/// 每帧样本数（sample_rate / 100）。
int aime_aec_frame(const aime_aec *a);
void aime_aec_destroy(aime_aec *a);

#ifdef __cplusplus
}
#endif
#endif
