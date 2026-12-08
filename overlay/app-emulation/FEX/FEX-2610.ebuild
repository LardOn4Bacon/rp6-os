# Copyright 1999-2026 Gentoo Authors
# Distributed under the terms of the GNU General Public License v2
#
# rp6-os overlay. The dependency set, vendored commit ids, and the
# clang-only configure block follow the Asahi overlay ebuild
# app-emulation/FEX/FEX-2610.ebuild (GPL-2). Upstream is FEX-Emu/FEX, MIT.
# Thunks and FEXConfig are not built: the Asahi ebuild generates thunks
# against an x86 rootfs during src_compile (app-emulation/fex-rootfs-gentoo).
# That rootfs is fetched later by scripts/fetch_fex_rootfs.py, not compiled
# into this package and not committed.

EAPI=8

inherit cmake

DESCRIPTION="Fast usermode x86 and x86-64 emulator for AArch64 Linux"
HOMEPAGE="https://fex-emu.com"

# Submodules at tag FEX-2610 (commit 14c92681), from
# `git ls-tree -r FEX-2610`. GitHub's tag archive ships the gitlink
# directories empty. This ebuild fetches every one the configured build
# compiles. Flags are BUILD_TESTING=OFF, BUILD_THUNKS=OFF,
# BUILD_FEXCONFIG=OFF, and the CMake defaults ENABLE_VIXL_*=OFF,
# ENABLE_ZYDIS=OFF, ENABLE_FEXCORE_PROFILER=OFF.
#
# Fetched (add_subdirectory or a compile include, and the tree is empty):
#   External/rpmalloc          ENABLE_FEX_ALLOCATOR defaults ON
#   External/jemalloc_glibc    ENABLE_JEMALLOC_GLIBC_ALLOC defaults ON
#   External/unordered_dense   find_package misses; no system package
#   External/drm-headers       fex-drm/*.h. libdrm 2.4.134 lacks asahi,
#                              nova, panthor, pvr, and xe
#   Source/Common/cpp-optparse not under External/, still a submodule
#
# Already populated in the tag archive: External/SoftFloat-3e,
# External/cephes, External/tiny-json.
#
# Left empty on purpose. CMake uses the system package instead:
#   External/fmt        dev-libs/libfmt
#   External/range-v3   dev-cpp/range-v3
#   External/xxhash     dev-libs/xxhash
# Not referenced with these flags: Catch2, Vulkan-Headers,
# fex-gcc-target-tests-bins, fex-gvisor-tests-bins, fex-posixtest-bins,
# tracy, vixl, zydis.
RPMALLOC_HASH="09142d726429416bfa7b459151515fe3ab7622dd"
JEMALLOC_GLIBC_HASH="8436195ad5e1bc347d9b39743af3d29abee59f06"
CPP_OPTPARSE_HASH="9f94388a339fcbb0bc95c17768eb786c85988f6e"
UNORDERED_DENSE_HASH="3234af2c03549bc85656bfd3a86993bf1cd8aef1"
DRM_HEADERS_HASH="3e49836995c1dcb3df709440ad2f270b569c6a5f"

SRC_URI="
	https://github.com/FEX-Emu/rpmalloc/archive/${RPMALLOC_HASH}.tar.gz -> rpmalloc-${RPMALLOC_HASH}.tar.gz
	https://github.com/FEX-Emu/jemalloc/archive/${JEMALLOC_GLIBC_HASH}.tar.gz -> jemalloc-glibc-${JEMALLOC_GLIBC_HASH}.tar.gz
	https://github.com/Sonicadvance1/cpp-optparse/archive/${CPP_OPTPARSE_HASH}.tar.gz -> cpp-optparse-${CPP_OPTPARSE_HASH}.tar.gz
	https://github.com/martinus/unordered_dense/archive/${UNORDERED_DENSE_HASH}.tar.gz -> unordered_dense-${UNORDERED_DENSE_HASH}.tar.gz
	https://github.com/FEX-Emu/drm-headers/archive/${DRM_HEADERS_HASH}.tar.gz -> drm-headers-${DRM_HEADERS_HASH}.tar.gz
	https://github.com/FEX-Emu/${PN}/archive/refs/tags/${P}.tar.gz
"

S="${WORKDIR}/${PN}-${P}"

LICENSE="MIT"
SLOT="0"
KEYWORDS="-* ~arm64"

BDEPEND="
	llvm-core/clang
	llvm-core/llvm
	llvm-core/lld
"
RDEPEND="
	dev-libs/xxhash
	>=dev-libs/libfmt-11.0.2:=
"
DEPEND="
	dev-cpp/range-v3
	>=sys-kernel/linux-headers-6.12
	${RDEPEND}
"

src_unpack() {
	default
	local -A deps=(
		[rpmalloc]="rpmalloc-${RPMALLOC_HASH}"
		[jemalloc_glibc]="jemalloc-${JEMALLOC_GLIBC_HASH}"
		[unordered_dense]="unordered_dense-${UNORDERED_DENSE_HASH}"
		[drm-headers]="drm-headers-${DRM_HEADERS_HASH}"
	)
	local dep
	# GitHub's tag archive omits empty submodule directories.
	mkdir -p "${S}/External" "${S}/Source/Common" || die
	for dep in "${!deps[@]}"; do
		if [[ -d ${S}/External/${dep} ]]; then
			rmdir "${S}/External/${dep}" || die
		fi
		mv "${WORKDIR}/${deps[${dep}]}" "${S}/External/${dep}" || die
	done
	if [[ -d ${S}/Source/Common/cpp-optparse ]]; then
		rmdir "${S}/Source/Common/cpp-optparse" || die
	fi
	mv "${WORKDIR}/cpp-optparse-${CPP_OPTPARSE_HASH}" "${S}/Source/Common/cpp-optparse" || die
}

src_configure() {
	# FEX's CMakeLists refuses GCC. tc-getCC keeps a CC that is already set.
	export CC=clang
	export CXX=clang++
	export AR=llvm-ar
	export NM=llvm-nm
	export RANLIB=llvm-ranlib
	local mycmakeargs=(
		-DBUILD_TESTING=False
		-DENABLE_CCACHE=False
		-DENABLE_LTO=False
		-DBUILD_FEXCONFIG=False
		-DBUILD_THUNKS=False
		-DENABLE_CLANG_THUNKS=False
		# The release tarball is not a git checkout. "detect" runs
		# git rev-parse, fails, and leaves GIT_HASH=Unknown, which the
		# header generator emits as illegal hex (0xUn, 0xkn, ...).
		# 14c92681 is the commit tag FEX-2610 points at.
		-DOVERRIDE_VERSION=FEX-2610
		-DOVERRIDE_HASH=14c92681f4d62cf84d901460e0358de09c8847a7
	)
	cmake_src_configure
}

src_install() {
	cmake_src_install
	# Upstream installs a precompressed man page that portage then compresses
	# again. Drop it; the binaries are the interface this image uses.
	rm -f "${ED}/usr/share/man/man1/FEX.1.gz" || die
}
