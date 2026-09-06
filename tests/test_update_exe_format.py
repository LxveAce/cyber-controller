"""Synthetic executable headers include real table layouts so a malformed field can be tested in
isolation.
"""
from __future__ import annotations

import struct

import pytest

from src.core import update_exe_format as ef

_ARM64 = 0x0100000C
_X86_64 = 0x01000007
_ARM = 12
_ARM64_32 = 0x0200000C


def _elf(machine=ef._EM_X86_64, kind=ef._ET_DYN):
    b = bytearray(512)
    b[:16] = b"\x7fELF" + bytes([2, 1, 1, 0, 0]) + b"\x00" * 7
    struct.pack_into("<HHIQQQIHHHHHH", b, 16, kind, machine, 1, 0x400100,
                     64, 0, 0, 64, 56, 1, 64, 0, 0)
    struct.pack_into("<IIQQQQQQ", b, 64, 1, 5, 0, 0x400000, 0x400000, 512, 512, 4096)
    return b


def _pe(machine=ef._PE_AMD64):
    b = bytearray(1024)
    b[:2] = b"MZ"
    struct.pack_into("<I", b, 0x3C, 0x80)
    b[0x80:0x84] = b"PE\x00\x00"
    is64 = machine != ef._PE_I386
    optsize = 240 if is64 else 224
    struct.pack_into("<HHIIIHH", b, 0x84, machine, 1, 0, 0, 0, optsize, 0x22)
    o = 0x98
    struct.pack_into("<H", b, o, 0x20B if is64 else 0x10B)
    struct.pack_into("<III", b, o + 16, 0x1000, 0x1000, 0 if is64 else 0x2000)
    if is64:
        struct.pack_into("<Q", b, o + 24, 0x140000000)
    else:
        struct.pack_into("<I", b, o + 28, 0x400000)
    struct.pack_into("<II", b, o + 32, 4096, 512)
    struct.pack_into("<HH", b, o + 40, 6, 0)
    struct.pack_into("<HH", b, o + 48, 6, 0)
    struct.pack_into("<II", b, o + 56, 8192, 512)
    struct.pack_into("<H", b, o + 68, 3)
    struct.pack_into("<I", b, o + (108 if is64 else 92), 16)
    s = o + optsize
    b[s:s + 8] = b".text\x00\x00\x00"
    struct.pack_into("<IIIIIIHHI", b, s + 8, 1, 4096, 512, 512, 0, 0, 0, 0, 0x60000020)
    b[512] = 0xC3
    return b


def _macho(cpu=_ARM64, endian="<"):
    b = bytearray(256)
    struct.pack_into(endian + "IiiIIIII", b, 0, 0xFEEDFACF, cpu, 0, 2, 2, 96, 0x200085, 0)
    struct.pack_into(endian + "II16sQQQQiiII", b, 32, 0x19, 72, b"__TEXT",
                     0x100000000, 4096, 0, 256, 7, 5, 0, 0)
    struct.pack_into(endian + "IIQQ", b, 104, 0x80000028, 24, 128, 0)
    return b


def _fat(cpus=(_X86_64, _ARM64), endian=">"):
    b = bytearray(512 * (len(cpus) + 1))
    struct.pack_into(endian + "II", b, 0, 0xCAFEBABE, len(cpus))
    for index, cpu in enumerate(cpus):
        offset = 512 * (index + 1)
        struct.pack_into(endian + "iiIII", b, 8 + index * 20, cpu, 0, offset, 256, 9)
        b[offset:offset + 256] = _macho(cpu)
    return b


@pytest.mark.parametrize("machine,key,kind", [
    (ef._EM_X86_64, "linux-x64", ef._ET_EXEC),
    (ef._EM_X86_64, "linux-x64", ef._ET_DYN),
    (ef._EM_AARCH64, "linux-arm64", ef._ET_DYN),
])
def test_complete_elf_controls(machine, key, kind):
    ef.validate_onefile_executable(_elf(machine, kind), key)


def test_elf_wrong_architecture_rejected():
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_elf(ef._EM_AARCH64), "linux-x64")
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_elf(ef._EM_X86_64), "linux-arm64")


def test_elf_32bit_rejected():
    b = _elf()
    b[4] = 1                                            # EI_CLASS ELFCLASS32
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "linux-x64")


def test_elf_non_executable_type_rejected():
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_elf(kind=1), "linux-x64")   # ET_REL is not runnable


@pytest.mark.parametrize("field,value", [
    ("ident_version", 0), ("version", 0), ("ehsize", 0), ("phentsize", 0),
    ("phoff", 0xFFFFFFFFFFFFFFFF),
])
def test_elf_contradictory_structural_header_is_rejected(field, value):
    # A valid ELF64 header must reference a complete program header table inside the prefix.
    b = _elf()
    fmt, offset = {"ident_version": ("B", 6), "version": ("I", 20), "ehsize": ("H", 52),
                   "phentsize": ("H", 54), "phoff": ("Q", 32)}[field]
    struct.pack_into("<" + fmt, b, offset, value)
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "linux-x64")


def test_complete_pe_portable_and_installer_distinction():
    ef.validate_onefile_executable(_pe(), "windows-x64")
    assert ef.validate_windows_installer(_pe(ef._PE_I386)) == ef._PE_I386
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_pe(ef._PE_I386), "windows-x64")


@pytest.mark.parametrize("variant", [
    "coff_truncated", "optional_truncated", "optional_absent", "optional_wrong_magic",
    "dll", "overlap_dos", "section_table_truncated",
])
def test_pe_malformed_structures_are_rejected(variant):
    # PE signatures alone don't establish a runnable image. Check the COFF and optional headers
    # and the full section table.
    b = _pe()
    if variant == "coff_truncated":
        b = b[:0x86]
    elif variant == "optional_truncated":
        b = b[:0x9A]
    elif variant == "optional_absent":
        struct.pack_into("<H", b, 0x94, 0)
    elif variant == "optional_wrong_magic":
        struct.pack_into("<H", b, 0x98, 0x1234)
    elif variant == "dll":
        struct.pack_into("<H", b, 0x96, 0x2022)
    elif variant == "overlap_dos":
        struct.pack_into("<I", b, 0x3C, 16)
        b[16:22] = b"PE\x00\x00\x64\x86"
    elif variant == "section_table_truncated":
        b = b[:0x98 + 240 + 8]
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "windows-x64")


def test_installer_rejects_truncated_coff_while_retaining_i386_bootstrap():
    assert ef.validate_windows_installer(_pe(ef._PE_I386)) == ef._PE_I386
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_windows_installer(_pe(ef._PE_I386)[:0x86])


def test_pe_bad_signature_rejected():
    b = _pe()
    b[0x80:0x84] = b"XXXX"
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "windows-x64")


@pytest.mark.parametrize("endian", ["<", ">"])
def test_complete_thin_arm64_controls(endian):
    ef.validate_onefile_executable(_macho(endian=endian), "macos-arm64")


def test_complete_fat_arm64_control():
    ef.validate_onefile_executable(_fat(), "macos-arm64")


@pytest.mark.parametrize("container", ["thin", "fat"])
@pytest.mark.parametrize("cpu", [_ARM, _ARM64_32, 0x0300000C])
def test_non_arm64_abi_is_not_promoted_by_low_cpu_bits(container, cpu):
    # The low 24 bits identify the ARM family. Both containers need the exact arm64 ABI to
    # distinguish arm and arm64_32.
    b = _macho(cpu) if container == "thin" else _fat((cpu,))
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "macos-arm64")


@pytest.mark.parametrize("variant", ["not_executable", "commands_truncated", "command_size_zero"])
def test_thin_macho_structural_rejections(variant):
    # A thin executable needs MH_EXECUTE and load commands that fit the declared region.
    b = _macho()
    if variant == "not_executable":
        struct.pack_into("<I", b, 12, 6)          # MH_DYLIB
    elif variant == "commands_truncated":
        b = b[:64]
    else:
        struct.pack_into("<I", b, 36, 0)          # first command cmdsize = 0
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "macos-arm64")


@pytest.mark.parametrize("variant", [
    "missing_later_descriptor", "zero_slice_size", "offset_past_bytes", "slice_wrong_cpu", "slice_not_macho",
])
def test_fat_arm64_descriptor_is_not_sufficient_slice_proof(variant):
    # A fat descriptor can mislabel a slice. Validate the table and the actual header at the
    # specified offset.
    b = _fat((_ARM64, _X86_64))                    # arm64 descriptor is index 0, slice at offset 512
    if variant == "missing_later_descriptor":
        struct.pack_into(">I", b, 4, 4)
        b = b[:64]
    elif variant == "zero_slice_size":
        struct.pack_into(">I", b, 20, 0)           # arm64 descriptor size = 0
    elif variant == "offset_past_bytes":
        struct.pack_into(">I", b, 16, 0xFFFFFF00)  # arm64 descriptor offset beyond the bytes
    elif variant == "slice_wrong_cpu":
        b[512:768] = _macho(_X86_64)               # slice at the arm64 offset is actually x86_64
    else:
        b[512:768] = b"\x00" * 256                 # slice at the arm64 offset is not a Mach-O
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "macos-arm64")


def test_byte_swapped_fat_header_is_rejected_as_non_canonical():
    # Apple's tools write big-endian fat headers. Reject byte-swapped headers instead of
    # guessing the descriptor count.
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_fat(endian="<"), "macos-arm64")


def test_wrong_format_for_key_rejected():
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_pe(), "linux-x64")
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_elf(), "windows-x64")


@pytest.mark.parametrize("key", ["linux-x64", "windows-x64", "macos-arm64"])
def test_public_header_minimum_and_all_zero_rejected(key):
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b"\x00" * 63, key)
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b"\x00" * ef.RECOMMENDED_HEADER_BYTES, key)


def test_unsupported_key_rejected():
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(_elf(), "linux-riscv64")


def test_installer_rejects_non_pe():
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_windows_installer(_elf())
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_windows_installer(b"\x00" * ef.MIN_HEADER_BYTES)


def _pe_dirs(num_dirs):
    # A coherent PE32+ whose optional header is sized exactly for `num_dirs` data directories.
    b = bytearray(2048)
    b[:2] = b"MZ"
    struct.pack_into("<I", b, 0x3C, 0x80)
    b[0x80:0x84] = b"PE\x00\x00"
    optsize = 112 + num_dirs * 8
    struct.pack_into("<HHIIIHH", b, 0x84, ef._PE_AMD64, 1, 0, 0, 0, optsize, 0x22)
    o = 0x98
    struct.pack_into("<H", b, o, 0x20B)
    struct.pack_into("<III", b, o + 16, 0x1000, 0x1000, 0)
    struct.pack_into("<Q", b, o + 24, 0x140000000)
    struct.pack_into("<II", b, o + 32, 4096, 512)
    struct.pack_into("<HH", b, o + 40, 6, 0)
    struct.pack_into("<HH", b, o + 48, 6, 0)
    struct.pack_into("<II", b, o + 56, 8192, 512)
    struct.pack_into("<H", b, o + 68, 3)
    struct.pack_into("<I", b, o + 108, num_dirs)
    s = o + optsize
    b[s:s + 8] = b".text\x00\x00\x00"
    struct.pack_into("<IIIIIIHHI", b, s + 8, 1, 4096, 512, 512, 0, 0, 0, 0, 0x60000020)
    return b


def _macho_one_cmd(cmdsize, cpu=_ARM64, endian="<"):
    # A thin arm64 MH_EXECUTE with a single load command of the given size.
    b = bytearray(max(256, 32 + cmdsize + 8))
    struct.pack_into(endian + "IiiIIIII", b, 0, 0xFEEDFACF, cpu, 0, 2, 1, cmdsize, 0x200085, 0)
    struct.pack_into(endian + "II", b, 32, 0x1B, cmdsize)
    return b


def test_pe_one_byte_optional_header_raises_format_error_not_struct_error():
    # A one-byte optional header can't hold the magic. Both entry points should report
    # ExecutableFormatError before unpacking it.
    b = _pe()
    struct.pack_into("<H", b, 0x94, 1)          # SizeOfOptionalHeader = 1
    b = bytes(b[:0x99])                          # bytes end one past opt_start (0x98)
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "windows-x64")
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_windows_installer(b)


@pytest.mark.parametrize("num_dirs", [0, 1, 16, 17])
def test_pe_variable_directory_count_controls_pass(num_dirs):
    ef.validate_onefile_executable(_pe_dirs(num_dirs), "windows-x64")


@pytest.mark.parametrize("bad", [17, 0xFFFFFFFF])
def test_pe_directory_count_exceeding_optional_header_rejected(bad):
    # The directory count must fit the declared optional header.
    b = _pe()                                    # PE32+ optsize 240 holds exactly 16 directories
    struct.pack_into("<I", b, 0x98 + 108, bad)
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "windows-x64")


@pytest.mark.parametrize("member_size", [1, 31, 32, 40, 127])
def test_fat_slice_cannot_borrow_beyond_declared_member_size(member_size):
    # Bytes after a member can't complete its header or commands.
    b = _fat((_ARM64, _X86_64))                  # arm64 member at offset 512; later bytes present
    struct.pack_into(">I", b, 20, member_size)   # arm64 descriptor size
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "macos-arm64")


@pytest.mark.parametrize("declared", [128, 256, 1024 * 1024])
def test_fat_member_prefix_control_passes_with_128_consumed(declared):
    b = _fat((_ARM64, _X86_64))
    struct.pack_into(">I", b, 20, declared)
    ef.validate_onefile_executable(bytes(b[:512 + 128]), "macos-arm64")
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(bytes(b[:512 + 127]), "macos-arm64")


@pytest.mark.parametrize("align,offset", [(10, 512), (32, 512), (0xFFFFFFFF, 512), (9, 513)])
def test_fat_slice_alignment_violations_rejected(align, offset):
    # A member's offset must satisfy its declared power-of-two alignment.
    b = _fat((_ARM64, _X86_64))
    struct.pack_into(">I", b, 16, offset)        # arm64 descriptor offset
    struct.pack_into(">I", b, 24, align)         # arm64 descriptor align exponent
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(b, "macos-arm64")


@pytest.mark.parametrize("align", [0, 3, 9])
def test_fat_slice_alignment_controls_pass(align):
    b = _fat((_ARM64, _X86_64))
    struct.pack_into(">I", b, 24, align)
    ef.validate_onefile_executable(b, "macos-arm64")


@pytest.mark.parametrize("container", ["thin", "fat"])
@pytest.mark.parametrize("cmdsize", [9, 12, 15])
def test_macho_command_size_must_be_8_aligned(container, cmdsize):
    # A 64-bit Mach-O command size must be a multiple of eight in both thin and universal
    # binaries.
    if container == "thin":
        b = _macho_one_cmd(cmdsize)
    else:
        b = _fat((_ARM64,))
        slice_bytes = _macho_one_cmd(cmdsize)
        b[512:512 + len(slice_bytes)] = slice_bytes
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(bytes(b), "macos-arm64")


def test_macho_8_aligned_single_command_passes():
    ef.validate_onefile_executable(_macho_one_cmd(16), "macos-arm64")


@pytest.mark.parametrize("endian", ["<", ">"])
@pytest.mark.parametrize("container", ["thin", "fat"])
def test_macho_command_header_must_fit_declared_region(endian, container):
    # The first command fills the region. Reading the second header would cross the boundary.
    b = bytearray(64)
    struct.pack_into(endian + "IiiIIIII", b, 0, 0xFEEDFACF, _ARM64, 0, 2, 2, 32, 0x200085, 0)
    struct.pack_into(endian + "II", b, 32, 0x19, 32)
    if container == "thin":
        blob = bytes(b)
    else:
        f = _fat((_ARM64,))
        f[512:512 + 64] = b
        struct.pack_into(">I", f, 20, 64)
        blob = bytes(f)
    with pytest.raises(ef.ExecutableFormatError):
        ef.validate_onefile_executable(blob, "macos-arm64")


def test_macho_two_command_region_control_passes():
    b = bytearray(64)
    struct.pack_into("<IiiIIIII", b, 0, 0xFEEDFACF, _ARM64, 0, 2, 2, 32, 0x200085, 0)
    struct.pack_into("<II", b, 32, 0x1B, 16)
    struct.pack_into("<II", b, 48, 0x1B, 16)
    ef.validate_onefile_executable(bytes(b), "macos-arm64")


def test_real_amd64_pe_validates():
    import os
    path = "C:/Windows/System32/notepad.exe"
    if not os.path.exists(path):
        pytest.skip("no local AMD64 PE available")
    with open(path, "rb") as fh:
        header = fh.read(ef.RECOMMENDED_HEADER_BYTES)
    assert ef.validate_windows_installer(header) == ef._PE_AMD64
    ef.validate_onefile_executable(header, "windows-x64")
