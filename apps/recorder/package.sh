#!/bin/zsh
# 打包 AIME 公开版（macOS）
#
# 用法：
#   ./package.sh                 默认构建公开版 DMG → dist/AIME-Public-<版本>.dmg
#   ./package.sh --public        同上（显式参数兼容）
#   ./package.sh --dev           本地开发调试包 → dist/AIME Dev.app（不生成 DMG）
#
# 可选正式签名与公证（通过环境变量启用）：
#   DEVELOPER_ID="Developer ID Application: Your Name (TEAMID)" \
#   NOTARY_PROFILE="your-notary-profile" \
#   ./package.sh
#
# 未设置 DEVELOPER_ID 时，优先使用本机钥匙串中的 "AIMeetings Local Signing" 证书，
# 若无则自动退回 ad-hoc 签名（-），任何 macOS 机器开箱即用。
# 本脚本永远不会修改 /Applications 下的任何已安装应用。
set -euo pipefail
cd "$(dirname "$0")"

MODE="public"
for a in "$@"; do
  case "$a" in
    --public) MODE="public" ;;
    --dev) MODE="dev" ;;
    *) echo "unknown argument: $a" >&2; exit 2 ;;
  esac
done

DEVELOPER_ID="${DEVELOPER_ID:-}"
NOTARY_PROFILE="${NOTARY_PROFILE:-}"

if [ "$MODE" = "public" ]; then
  BUILD=".build-public"
  swift build -c release --build-path "$BUILD" -Xswiftc -DAIME_PUBLIC
  NAME="AIME"
  ID="com.meetingtranscriber.app.public"
  OUTDIR="$(mktemp -d /tmp/aime-public.XXXXXX)"
  trap 'rm -rf "$OUTDIR"' EXIT
else
  BUILD=".build"
  swift build -c release --build-path "$BUILD" -Xswiftc -DAIME_PUBLIC
  NAME="AIME Dev"
  ID="com.meetingtranscriber.app.dev"
  OUTDIR="dist"
  mkdir -p "$OUTDIR"
fi

A="$OUTDIR/$NAME.app"
rm -rf "$A"
mkdir -p "$A/Contents/MacOS" "$A/Contents/Resources"
cp "$BUILD/release/SantRecorder" "$A/Contents/MacOS/AIME"
cp Resources/AppIcon.icns "$A/Contents/Resources/"
cp Resources/Info.plist "$A/Contents/Info.plist"

/usr/libexec/PlistBuddy \
  -c "Set :CFBundleIdentifier $ID" \
  -c "Set :CFBundleName $NAME" \
  -c "Set :CFBundleDisplayName $NAME" \
  "$A/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Delete :NSBluetoothAlwaysUsageDescription" "$A/Contents/Info.plist" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Delete :NSLocalNetworkUsageDescription" "$A/Contents/Info.plist" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Set :NSCalendarsFullAccessUsageDescription AIME 读取日历里正在进行的会议标题用于录音命名（只读，不修改日历）。" "$A/Contents/Info.plist"

# 代码签名：Developer ID（Hardened Runtime） → 本地自签证书 → ad-hoc
if [ -n "$DEVELOPER_ID" ]; then
  echo "signing with Developer ID (hardened runtime)..."
  codesign --force --options runtime --timestamp --entitlements entitlements.plist -s "$DEVELOPER_ID" "$A"
elif security find-identity -v -p codesigning 2>/dev/null | grep -q "AIMeetings Local Signing"; then
  echo "signing with local certificate (AIMeetings Local Signing)..."
  codesign --force --entitlements entitlements.plist -s "AIMeetings Local Signing" "$A"
else
  echo "signing ad-hoc (-)..."
  codesign --force --entitlements entitlements.plist -s - "$A"
fi
codesign --verify --strict "$A"
echo "built $A ($ID)"

# 泄漏扫描（源码 + 编译产物）
BIN="$A/Contents/MacOS/AIME"
LEAK=0
KEY="$(security find-generic-password -s aime.recorder.gateway -w 2>/dev/null || true)"
if [ -n "$KEY" ]; then
  for frag in "$KEY" "${KEY:0:12}" "${KEY: -12}"; do
    if [ -n "$frag" ] && grep -rqaF -- "$frag" "$A"; then
      echo "LEAK: local keychain gateway key fragment found in bundle" >&2
      LEAK=1
    fi
  done
fi

DEFAULT_PATTERNS=(voice_live)
EXTRA_PATTERNS=(${=AIME_LEAK_PATTERNS:-})
for pat in "${DEFAULT_PATTERNS[@]}" "${EXTRA_PATTERNS[@]}"; do
  [ -z "$pat" ] && continue
  if strings -a "$BIN" | grep -qiF -- "$pat"; then
    echo "LEAK: '$pat' found in compiled binary" >&2
    LEAK=1
  fi
done

if [ -e "$A/Contents/Resources/voice_live.py" ]; then
  echo "LEAK: voice_live.py bundled" >&2
  LEAK=1
fi
if /usr/libexec/PlistBuddy -c "Print :NSBluetoothAlwaysUsageDescription" "$A/Contents/Info.plist" >/dev/null 2>&1; then
  echo "LEAK: Bluetooth usage string present" >&2
  LEAK=1
fi

if [ "$LEAK" -ne 0 ]; then
  echo "refusing to package due to leak scan failure" >&2
  exit 4
fi
echo "leak scan clean"

if [ "$MODE" = "dev" ]; then
  echo "dev app ready at $A"
  exit 0
fi

VER="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$A/Contents/Info.plist")"
mkdir -p dist
DMG="dist/AIME-Public-$VER.dmg"
ln -s /Applications "$OUTDIR/Applications"
rm -f "$DMG"
hdiutil create -volname "AIME $VER" -srcfolder "$OUTDIR" -ov -format UDZO "$DMG" >/dev/null

# 公证（仅当同时提供 DEVELOPER_ID 与 NOTARY_PROFILE 时）
if [ -n "$DEVELOPER_ID" ] && [ -n "$NOTARY_PROFILE" ]; then
  echo "signing DMG and submitting for notarization..."
  codesign --force --timestamp -s "$DEVELOPER_ID" "$DMG"
  xcrun notarytool submit "$DMG" --keychain-profile "$NOTARY_PROFILE" --wait
  xcrun stapler staple "$DMG"
  echo "notarized and stapled $DMG"
fi

/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u "$A" 2>/dev/null || true
echo "dmg $DMG"
