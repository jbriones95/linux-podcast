maintainer="Jose Briones <thedumbphoneshow@gmail.com>"
pkgname=postcast
pkgver=0.2.6
pkgrel=0
pkgdesc="GTK4 podcast manager for postmarketOS"
url="https://github.com/jbriones95/linux-podcast"
arch="all"
license="GPL-3.0-or-later"
depends="python3 py3-gobject3 py3-feedparser gtk4.0 libadwaita glib-networking ca-certificates gstreamer gst-plugins-base gst-plugins-good gst-libav"
makedepends="py3-build py3-installer py3-setuptools py3-wheel"
checkdepends="py3-feedparser"
source="postcast-$pkgver.tar.gz::https://github.com/jbriones95/linux-podcast/archive/refs/tags/v$pkgver.tar.gz"
builddir="$srcdir/linux-podcast-$pkgver"

build() {
	python3 -m build -n -w
}

check() {
	python3 -m unittest discover -s tests -v
}

package() {
	python3 -m installer -d "$pkgdir" dist/*.whl

	# Install a relocatable launcher instead of the generated console script,
	# whose buildroot interpreter path is not portable.
	install -Dm755 /dev/stdin "$pkgdir/usr/bin/postcast" <<'LAUNCH'
#!/usr/bin/python3
from postcast.__main__ import main
import sys

sys.exit(main())
LAUNCH

	install -Dm644 "$builddir/data/io.postcast.Postcast.desktop" \
		"$pkgdir/usr/share/applications/io.postcast.Postcast.desktop"
	install -Dm644 "$builddir/data/io.postcast.Postcast.metainfo.xml" \
		"$pkgdir/usr/share/metainfo/io.postcast.Postcast.metainfo.xml"
	install -Dm644 "$builddir/data/io.postcast.Postcast.svg" \
		"$pkgdir/usr/share/icons/hicolor/scalable/apps/io.postcast.Postcast.svg"
	install -Dm644 "$builddir/LICENSE" \
		"$pkgdir/usr/share/licenses/$pkgname/LICENSE"
	install -Dm755 /dev/stdin "$pkgdir/usr/bin/postcast-refresh" <<'LAUNCH'
#!/usr/bin/python3
from postcast.refresh import main
import sys

sys.exit(main())
LAUNCH
	install -Dm644 "$builddir/data/io.postcast.refresh.service" \
		"$pkgdir/usr/lib/systemd/user/io.postcast.refresh.service"
	install -Dm644 "$builddir/data/io.postcast.refresh.timer" \
		"$pkgdir/usr/lib/systemd/user/io.postcast.refresh.timer"
}

sha512sums="
5f558d51424197827f9833ae409488f71625f449f72c13d07c0fc932d86f5545f97c7cf63e485937af3b87f2b1e8c4a06d57b3a974ef722726a76803d536d710  postcast-0.2.6.tar.gz
"
