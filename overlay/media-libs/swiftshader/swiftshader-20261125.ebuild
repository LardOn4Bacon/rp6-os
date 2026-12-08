# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2
#
# rp6-os overlay. Upstream is google/swiftshader, Apache-2.0, commit
# 391ec386e00f0918de2aff8841419bda24cdbf71 (2026-11-25).
# Reactor uses the in-tree Subzero backend so this package does not
# download SwiftShader's LLVM submodule and does not change the Mesa
# pin. It is the Vulkan ICD for gamescope --backend headless under QEMU.
# The Pocket 6 session uses Mesa Turnip and does not install this ICD.

EAPI=8

inherit cmake multilib

SWIFTSHADER_COMMIT="391ec386e00f0918de2aff8841419bda24cdbf71"

DESCRIPTION="CPU implementation of Vulkan"
HOMEPAGE="https://swiftshader.googlesource.com/SwiftShader"
SRC_URI="https://github.com/google/swiftshader/archive/${SWIFTSHADER_COMMIT}.tar.gz -> swiftshader-${SWIFTSHADER_COMMIT}.tar.gz"
S="${WORKDIR}/swiftshader-${SWIFTSHADER_COMMIT}"

LICENSE="Apache-2.0"
SLOT="0"
KEYWORDS="~arm64"

src_configure() {
	local mycmakeargs=(
		-DCMAKE_BUILD_TYPE=Release
		-DREACTOR_BACKEND=Subzero
		-DSWIFTSHADER_BUILD_TESTS=OFF
		-DSWIFTSHADER_BUILD_BENCHMARKS=OFF
		-DSWIFTSHADER_BUILD_PVR=OFF
		-DSWIFTSHADER_BUILD_WSI_XCB=OFF
		-DSWIFTSHADER_BUILD_WSI_WAYLAND=OFF
		-DREACTOR_EMIT_DEBUG_INFO=OFF
		-DSWIFTSHADER_WARNINGS_AS_ERRORS=OFF
	)
	cmake_src_configure
}

src_install() {
	local built libdir
	built=$(find "${BUILD_DIR}" \( -name 'libvk_swiftshader.so' -o -name 'vk_swiftshader.so' \) -print -quit) || die
	[[ -n ${built} ]] || die "swiftshader did not produce a Vulkan library"
	libdir="/usr/$(get_libdir)"
	exeinto "${libdir}"
	newexe "${built}" libvk_swiftshader.so
	cat > "${T}/vk_swiftshader_icd.json" <<-EOF || die
	{
	    "file_format_version": "1.0.0",
	    "ICD": {
	        "library_path": "${libdir}/libvk_swiftshader.so",
	        "api_version": "1.3.0"
	    }
	}
	EOF
	insinto /usr/share/vulkan/icd.d
	doins "${T}/vk_swiftshader_icd.json"
}
