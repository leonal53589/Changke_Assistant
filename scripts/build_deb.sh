#!/usr/bin/env bash
# Build in a new directory. No in-place cleanup of earlier packages or user data.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
base="${CHANGKE_BUILD_DIR:-$PWD/build}"
mkdir -p "$base"
base="$(cd "$base" && pwd)"
stage="$(mktemp -d "$base/package-linux-XXXXXXXX")"
root="$stage/deb"
version="$(python3 scripts/release.py version)"
arch="$(dpkg --print-architecture)"
package="$stage/changke-fetch_${version}_${arch}.deb"
echo "构建目录 $stage"

python3 -c 'import gi; gi.require_version("Gtk", "3.0"); assert set(gi.Repository.get_default().enumerate_versions("WebKit2")) & {"4.0", "4.1"}, "需要 WebKit2 4.0 或 4.1"'
python3 -m PyInstaller --workpath "$stage/work" --distpath "$stage/dist" changke-fetch.spec
app="$stage/dist/changke-fetch"
test -x "$app/_internal/playwright/driver/node"
test -f "$app/_internal/gui/index.html"
CHANGKE_DATA_DIR="$stage/check/data" CHANGKE_DOWNLOAD_DIR="$stage/check/files" \
    "$app/changke-fetch" --check-runtime

mkdir -p "$root"/{DEBIAN,opt,usr/bin,usr/share/applications,usr/share/pixmaps}
cp -a "$app" "$root/opt/"
ln -s /opt/changke-fetch/changke-fetch "$root/usr/bin/changke-fetch"
install -m 644 assets/icon.png "$root/usr/share/pixmaps/changke-fetch.png"
install -m 644 assets/changke-fetch.desktop "$root/usr/share/applications/"
install -Dm 644 LICENSE "$root/usr/share/doc/changke-fetch/copyright"
for size in 16 32 48 64 128 256; do
    install -Dm 644 "assets/icon_${size}x${size}.png" "$root/usr/share/icons/hicolor/${size}x${size}/apps/changke-fetch.png"
done
cat > "$root/DEBIAN/control" <<CONTROL
Package: changke-fetch
Version: $version
Section: education
Priority: optional
Architecture: $arch
Maintainer: Changke_Fetch contributors
Depends: libc6 (>= $(getconf GNU_LIBC_VERSION | cut -d' ' -f2)), gir1.2-gtk-3.0, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0, poppler-utils, xdg-utils, ca-certificates
Recommends: fonts-noto-cjk, libnotify-bin
Suggests: chromium | chromium-browser | google-chrome-stable | microsoft-edge-stable, unrar
Installed-Size: $(du -sk "$root" | cut -f1)
CONTROL
python3 scripts/release.py homepage >> "$root/DEBIAN/control"
cat >> "$root/DEBIAN/control" <<'CONTROL'
Description: 荔园畅课助手（非官方公开测试版）
 由社区维护，独立于学校及教学平台。帮助学生跟踪作业截止日、下载课程资料、生成和修改本机作业文件。
CONTROL
# Let dpkg remove only its own files. Never recursively delete the installation directory.
chmod -R u+rwX,go+rX,go-w "$root"
dpkg-deb --root-owner-group -Zxz -z3 --build "$root" "$package"
python3 scripts/release.py checksum "$package"
echo "已生成 $package"
