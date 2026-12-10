#!/bin/zsh
# 重新生成 lib/libaime_aec.a（arm64 + x86_64，macOS 14.2+）：WebRTC AudioProcessing v2.1（PulseAudio 维护的独立版，BSD）
# + abseil，静态链接成一个库，外加 src/aime_aec.cc 这层 C 接口。要 meson（pip install meson）、ninja、Xcode。
# 产物提交进仓库，平时 swift build 不需要跑这个脚本。
set -e
cd "$(dirname "$0")"
HERE=$PWD
WORK=${AEC_WORK:-$HOME/.cache/aime-aec3-build}
VER=v2.1
mkdir -p "$WORK" lib
cd "$WORK"
if [ ! -d webrtc-audio-processing-$VER ]; then
  curl -fsSL -o wap.tgz https://gitlab.freedesktop.org/pulseaudio/webrtc-audio-processing/-/archive/$VER/webrtc-audio-processing-$VER.tar.gz
  tar xzf wap.tgz
fi
cd webrtc-audio-processing-$VER
LIBS=()
for ARCH in arm64 x86_64; do
  B=build-$ARCH
  if [ ! -f $B/build.ninja ]; then
    CROSS=()
    if [ $ARCH = x86_64 ]; then
      printf "[binaries]\nc='clang'\ncpp='clang++'\nar='ar'\nstrip='strip'\n[built-in options]\nc_args=['-arch','x86_64','-mmacosx-version-min=14.2']\ncpp_args=['-arch','x86_64','-mmacosx-version-min=14.2']\nc_link_args=['-arch','x86_64']\ncpp_link_args=['-arch','x86_64']\n[host_machine]\nsystem='darwin'\ncpu_family='x86_64'\ncpu='x86_64'\nendian='little'\n" > x86.ini
      CROSS=(--cross-file x86.ini)
    else
      export CFLAGS="-mmacosx-version-min=14.2" CXXFLAGS="-mmacosx-version-min=14.2"
    fi
    meson setup $B --default-library=static -Dbuildtype=release --force-fallback-for=abseil-cpp "${CROSS[@]}"
    unset CFLAGS CXXFLAGS
  fi
  ninja -C $B
  ABSL=$(ls -d $B/subprojects/abseil-cpp-*)
  ABSLSRC=$(ls -d subprojects/abseil-cpp-* | head -1)
  clang++ -std=c++17 -O2 -arch $ARCH -mmacosx-version-min=14.2 -DWEBRTC_POSIX -DWEBRTC_MAC -DWEBRTC_LIBRARY_IMPL \
    -I webrtc -I "$ABSLSRC" -I "$HERE/include" -c "$HERE/src/aime_aec.cc" -o $B/aime_aec.o
  libtool -static -o $B/libaime_aec.a $B/aime_aec.o $(find $B -name '*.a' ! -name libaime_aec.a ! -path '*/examples/*')
  strip -S $B/libaime_aec.a 2>/dev/null || true
  LIBS+=($B/libaime_aec.a)
done
lipo -create "${LIBS[@]}" -output "$HERE/lib/libaime_aec.a"
cp COPYING "$HERE/LICENSE-webrtc"
cp "$(ls -d subprojects/abseil-cpp-* | head -1)/LICENSE" "$HERE/LICENSE-abseil"
lipo -info "$HERE/lib/libaime_aec.a"
ls -la "$HERE/lib/libaime_aec.a"
rm -rf "$HERE/AimeAECC.xcframework"
xcodebuild -create-xcframework -library "$HERE/lib/libaime_aec.a" -headers "$HERE/include" -output "$HERE/AimeAECC.xcframework"
rm -rf "$HERE/lib"
