# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2
#
# rp6-os overlay. Upstream is libretro/RetroArch, GPL-3.
# The configure switches follow the guru overlay's RetroArch ebuild
# (GPL-2) cut down to the Wayland, Vulkan, and SDL2 frontend this
# image boots. No libretro core, BIOS, or game is installed.
# Gentoo's main tree had no games-emulation/retroarch ebuild when this
# was added. KEYWORDS is ~arm64. vulkan is not limited to amd64.

EAPI=8

inherit toolchain-funcs

DESCRIPTION="Frontend for libretro cores"
HOMEPAGE="https://www.retroarch.com/"
SRC_URI="https://github.com/libretro/RetroArch/archive/refs/tags/v${PV}.tar.gz -> ${P}.tar.gz"
S="${WORKDIR}/RetroArch-${PV}"

LICENSE="GPL-3"
SLOT="0"
KEYWORDS="~arm64"

# One configuration. There is no IUSE: this image always builds the
# Wayland/Vulkan/SDL2 frontend with ALSA and PipeWire audio.
RDEPEND="
	dev-libs/wayland
	media-libs/alsa-lib
	media-libs/freetype:2
	media-libs/libglvnd
	media-libs/libsdl2[alsa,joystick,video]
	media-libs/mesa[opengl,vulkan,wayland,X]
	media-libs/vulkan-loader
	media-video/pipewire:=
	sys-libs/zlib
	virtual/udev
	x11-libs/libxkbcommon
"
DEPEND="
	${RDEPEND}
	dev-libs/wayland-protocols
	dev-util/vulkan-headers
"
BDEPEND="
	dev-util/wayland-scanner
	virtual/pkgconfig
"

src_configure() {
	tc-export CC CXX
	# Defaults of "no" only accept --enable (neon, sse, dbus). Defaults
	# of "yes" only accept --disable (dynamic, discord). auto accepts both.
	# --disable-neon would be rejected by qb. NEON stays at its default, off.
	# Vulkan refuses a build with glslang forced off. The tarball vendors
	# glslang, so it is baked in instead of linked from the system.
	./configure \
		--prefix="${EPREFIX}/usr" \
		--enable-alsa \
		--enable-egl \
		--enable-freetype \
		--enable-materialui \
		--enable-networking \
		--enable-opengl \
		--enable-ozone \
		--enable-pipewire \
		--enable-rgui \
		--enable-sdl2 \
		--enable-threads \
		--enable-udev \
		--enable-vulkan \
		--enable-wayland \
		--enable-xmb \
		--enable-zlib \
		--enable-builtinglslang \
		--disable-builtinzlib \
		--disable-cg \
		--disable-discord \
		--disable-ffmpeg \
		--disable-flac \
		--disable-jack \
		--disable-kms \
		--disable-pulse \
		--disable-qt \
		--disable-sdl \
		--disable-systemd \
		--disable-v4l2 \
		--disable-x11 \
		|| die "configure failed"
}

src_compile() {
	emake || die "emake failed"
}

src_install() {
	emake DESTDIR="${D}" install || die "install failed"
}
