"""Check a staged prefix for executable format and CPU before replacement. No I/O or dispatch.
Reject unsupported hosts and incomplete structures. The prefix must contain fixed headers,
declared tables and any fat slice header at its declared offset. Prefix length cannot stand
in for file length.

Accept ELF ET_EXEC and ET_DYN because position-independent executables use ET_DYN. Check
Windows installers only for valid PE structure. Inno Setup permits a 32-bit bootstrap to
install a 64-bit app with ArchitecturesInstallIn64BitMode=x64compatible. Check packaged
architecture separately.

CPU alone cannot establish Linux GLIBC floors (x64 2.35, ARM64 2.39) or the macOS deployment
target.
"""

from __future__ import annotations

import struct

# Enough leading bytes to reach a PE header via e_lfanew (which is small in practice) and to read ELF/Mach-O
# identification and tables. Callers read at least this many bytes of the staged file and pass them in.
MIN_HEADER_BYTES = 64
RECOMMENDED_HEADER_BYTES = 4096

# The onefile keys this validator understands (the installer is validated separately).
_ONEFILE_KEYS = frozenset({"windows-x64", "linux-x64", "linux-arm64", "macos-arm64"})

_EM_X86_64 = 62
_EM_AARCH64 = 183
_ET_EXEC = 2
_ET_DYN = 3          # PIE executables can use ET_DYN.
_ELF_EHSIZE = 64     # ELF64 fixed header size
_ELF_PHENTSIZE = 56  # ELF64 program-header entry size

_PE_AMD64 = 0x8664
_PE_I386 = 0x014C
_PE_ARM64 = 0xAA64
_IMAGE_FILE_EXECUTABLE_IMAGE = 0x0002
_IMAGE_FILE_DLL = 0x2000
_PE_OPT_MAGIC_PE32 = 0x010B
_PE_OPT_MAGIC_PE32_PLUS = 0x020B
_PE_OPT_MIN_PE32 = 96          # fixed optional header through NumberOfRvaAndSizes (PE32)
_PE_OPT_MIN_PE32_PLUS = 112    # fixed optional header through NumberOfRvaAndSizes (PE32+)
_PE_NUMRVA_OFF_PE32 = 92       # NumberOfRvaAndSizes offset within a PE32 optional header
_PE_NUMRVA_OFF_PE32_PLUS = 108 # NumberOfRvaAndSizes offset within a PE32+ optional header

# Thin Mach-O files allow either byte order. Apple writes universal headers in big-endian
# order.
_MACHO_MAGIC_64 = 0xFEEDFACF
_MACHO_CIGAM_64 = 0xCFFAEDFE
_FAT_MAGIC = 0xCAFEBABE
_FAT_CIGAM = 0xBEBAFECA
_MH_EXECUTE = 2
# Match the full ABI. Checking only the ARM family would accept arm and arm64_32 as arm64.
_CPU_ARM64 = 0x0100000C
_FAT_ARCH_SIZE = 20   # cputype, cpusubtype, offset, size, align
_FAT_MAX_ARCHES = 64


class ExecutableFormatError(Exception):
    """The staged file's format/architecture does not match the expected platform key. Caller stays put."""


def _validate_elf(header: bytes, want_machine: int) -> None:
    if len(header) < _ELF_EHSIZE:
        raise ExecutableFormatError("ELF64 header is incomplete")
    if header[:4] != b"\x7fELF":
        raise ExecutableFormatError("not an ELF file")
    if header[4] != 2:                       # EI_CLASS ELFCLASS64
        raise ExecutableFormatError("ELF is not 64-bit")
    ei_data = header[5]
    if ei_data == 1:
        endian = "<"
    elif ei_data == 2:
        endian = ">"
    else:
        raise ExecutableFormatError("ELF has an invalid data-encoding byte (EI_DATA)")
    if header[6] != 1:                       # EI_VERSION must be EV_CURRENT
        raise ExecutableFormatError("ELF identification version is not EV_CURRENT")
    e_type, e_machine = struct.unpack_from(endian + "HH", header, 16)
    e_version = struct.unpack_from(endian + "I", header, 20)[0]
    e_phoff = struct.unpack_from(endian + "Q", header, 32)[0]
    e_ehsize, e_phentsize, e_phnum = struct.unpack_from(endian + "HHH", header, 52)
    if e_version != 1:                       # e_version EV_CURRENT
        raise ExecutableFormatError("ELF version is not EV_CURRENT")
    if e_ehsize != _ELF_EHSIZE:
        raise ExecutableFormatError(f"ELF header size is not 64 (e_ehsize={e_ehsize})")
    if e_type not in (_ET_EXEC, _ET_DYN):
        raise ExecutableFormatError(f"ELF is not an executable (e_type={e_type})")
    if e_machine != want_machine:
        raise ExecutableFormatError(f"ELF architecture mismatch (e_machine={e_machine}, want {want_machine})")
    if e_phnum:
        if e_phentsize != _ELF_PHENTSIZE:
            raise ExecutableFormatError(f"ELF program-header entry size is not 56 (e_phentsize={e_phentsize})")
        end = e_phoff + e_phnum * e_phentsize
        if e_phoff < _ELF_EHSIZE or end > len(header):
            raise ExecutableFormatError("ELF program-header table is outside the provided header bytes")


def _validate_macho_arm64(header: bytes) -> None:
    if len(header) < 8:
        raise ExecutableFormatError("Mach-O header too short")
    magic_be = struct.unpack_from(">I", header, 0)[0]
    if magic_be == _FAT_MAGIC:
        _validate_fat_macho_arm64(header)
        return
    if magic_be == _FAT_CIGAM:
        # Reject swapped universal headers rather than guessing the encoding.
        raise ExecutableFormatError("non-canonical (byte-swapped) fat Mach-O header is not a supported universal binary")
    _validate_thin_macho_arm64(header)


def _validate_thin_macho_arm64(header: bytes) -> None:
    if len(header) < 32:
        raise ExecutableFormatError("thin Mach-O header is incomplete")
    magic_be = struct.unpack_from(">I", header, 0)[0]
    magic_le = struct.unpack_from("<I", header, 0)[0]
    if magic_le == _MACHO_MAGIC_64:
        endian = "<"
    elif magic_be == _MACHO_MAGIC_64:
        endian = ">"
    else:
        raise ExecutableFormatError("not a 64-bit thin Mach-O file")
    cputype = struct.unpack_from(endian + "i", header, 4)[0]
    filetype, ncmds, sizeofcmds = struct.unpack_from(endian + "III", header, 12)
    if (cputype & 0xFFFFFFFF) != _CPU_ARM64:
        raise ExecutableFormatError(f"Mach-O CPU is not the exact arm64 ABI (cputype={cputype})")
    if filetype != _MH_EXECUTE:
        raise ExecutableFormatError(f"Mach-O is not an executable (filetype={filetype})")
    # Commands must exactly fill the declared region.
    end = 32 + sizeofcmds
    if ncmds == 0 or sizeofcmds < 8 * ncmds or end > len(header):
        raise ExecutableFormatError("Mach-O load commands are truncated or implausible")
    off = 32
    for _ in range(ncmds):
        # The aggregate size check cannot tell whether an earlier command left room for this
        # eight-byte header.
        if off + 8 > end:
            raise ExecutableFormatError("Mach-O load-command header exceeds the declared region")
        cmdsize = struct.unpack_from(endian + "I", header, off + 4)[0]
        # A 64-bit Mach-O load command size must be >= 8 and a multiple of 8 (loader.h), and fit the region.
        if cmdsize < 8 or cmdsize % 8 != 0 or off + cmdsize > end:
            raise ExecutableFormatError("Mach-O load command has an invalid size")
        off += cmdsize
    if off != end:
        raise ExecutableFormatError("Mach-O load commands do not fill the declared region")


def _validate_fat_macho_arm64(header: bytes) -> None:
    # Fat header (big-endian): magic, nfat_arch, then nfat_arch × (cputype, cpusubtype, offset, size, align).
    if len(header) < 8:
        raise ExecutableFormatError("fat Mach-O header is incomplete")
    nfat = struct.unpack_from(">I", header, 4)[0]
    if nfat == 0 or nfat > _FAT_MAX_ARCHES:
        raise ExecutableFormatError(f"fat Mach-O architecture count is implausible (nfat={nfat})")
    table_end = 8 + nfat * _FAT_ARCH_SIZE
    if table_end > len(header):
        raise ExecutableFormatError("fat Mach-O descriptor table is truncated")
    for i in range(nfat):
        cputype, _cpusubtype, offset, size, align = struct.unpack_from(">iiIII", header, 8 + i * _FAT_ARCH_SIZE)
        if (cputype & 0xFFFFFFFF) != _CPU_ARM64:
            continue
        if size == 0:
            raise ExecutableFormatError("fat Mach-O arm64 slice has zero size")
        if offset < table_end or offset >= len(header):
            raise ExecutableFormatError("fat Mach-O arm64 slice offset is outside the provided bytes (incomplete)")
        if align > 31:                                     # a 32-bit fat offset cannot satisfy an enormous 2**align
            raise ExecutableFormatError(f"fat Mach-O slice alignment exponent is unsupported (align={align})")
        if offset % (1 << align) != 0:
            raise ExecutableFormatError(f"fat Mach-O slice offset violates its declared alignment (offset={offset}, align={align})")
        # Validate the slice itself within both the supplied prefix and the declared member
        # size. A table label alone cannot establish the architecture.
        _validate_thin_macho_arm64(header[offset:offset + size])
        return
    raise ExecutableFormatError("fat Mach-O has no arm64 slice")


def _parse_pe(header: bytes) -> int:
    """Validate a complete-enough PE EXECUTABLE image header and return its COFF machine value.

    Requires MZ, a PE signature outside the DOS header, a full COFF header, an executable (non-DLL) image, a
    coherent PE32/PE32+ optional header contained in the provided bytes, and a contained declared section
    table. Raises :class:`ExecutableFormatError` otherwise. Does NOT check the machine value (that is the
    caller's portable-vs-installer decision).
    """
    if len(header) < 0x40 or header[:2] != b"MZ":
        raise ExecutableFormatError("not a PE/MZ file")
    e_lfanew = struct.unpack_from("<I", header, 0x3C)[0]
    if e_lfanew < 0x40:
        raise ExecutableFormatError("PE header offset overlaps the DOS header")
    coff = e_lfanew + 4
    if coff + 20 > len(header):
        raise ExecutableFormatError("PE/COFF header is truncated")
    if header[e_lfanew:e_lfanew + 4] != b"PE\x00\x00":
        raise ExecutableFormatError("missing PE signature")
    machine, nsections = struct.unpack_from("<HH", header, coff)
    opt_size, characteristics = struct.unpack_from("<HH", header, coff + 16)
    if not characteristics & _IMAGE_FILE_EXECUTABLE_IMAGE:
        raise ExecutableFormatError("PE is not an executable image")
    if characteristics & _IMAGE_FILE_DLL:
        raise ExecutableFormatError("PE is a DLL, not an executable")
    opt_start = coff + 20
    if opt_size == 0 or opt_start + opt_size > len(header):
        raise ExecutableFormatError("PE optional header is absent or truncated")
    if opt_size < 2:                                   # the 2-byte magic must fit the declared span (and prefix)
        raise ExecutableFormatError("PE optional header is too small for its magic")
    opt_magic = struct.unpack_from("<H", header, opt_start)[0]
    if opt_magic == _PE_OPT_MAGIC_PE32_PLUS:
        min_opt, numrva_off = _PE_OPT_MIN_PE32_PLUS, _PE_NUMRVA_OFF_PE32_PLUS
    elif opt_magic == _PE_OPT_MAGIC_PE32:
        min_opt, numrva_off = _PE_OPT_MIN_PE32, _PE_NUMRVA_OFF_PE32
    else:
        raise ExecutableFormatError(f"PE optional header magic is invalid (0x{opt_magic:04x})")
    if opt_size < min_opt:
        raise ExecutableFormatError("PE optional header is too small to be coherent")
    # All eight-byte directory entries must fit in the optional header. Trailing section bytes
    # cannot count toward its size.
    num_dirs = struct.unpack_from("<I", header, opt_start + numrva_off)[0]
    if min_opt + num_dirs * 8 > opt_size:
        raise ExecutableFormatError(f"PE data-directory count exceeds the optional header (n={num_dirs})")
    sect_start = opt_start + opt_size
    if sect_start + nsections * 40 > len(header):
        raise ExecutableFormatError("PE section table is truncated")
    return machine


def _validate_pe(header: bytes, want_machine: int) -> None:
    machine = _parse_pe(header)
    if machine != want_machine:
        raise ExecutableFormatError(f"PE architecture mismatch (machine={machine:#06x}, want {want_machine:#06x})")


def validate_onefile_executable(header: bytes, key: str) -> None:
    """Require a complete onefile header matching one of the four platform keys. Raise
    ExecutableFormatError for incomplete structures or format and CPU mismatches. Runtime
    compatibility requires separate checks. Use validate_windows_installer for installers.
    """
    if key not in _ONEFILE_KEYS:
        raise ExecutableFormatError(f"unsupported onefile key {key!r}")
    if not isinstance(header, (bytes, bytearray)) or len(header) < MIN_HEADER_BYTES:
        raise ExecutableFormatError("header is too short to validate")
    header = bytes(header)
    if key == "windows-x64":
        _validate_pe(header, _PE_AMD64)
    elif key == "linux-x64":
        _validate_elf(header, _EM_X86_64)
    elif key == "linux-arm64":
        _validate_elf(header, _EM_AARCH64)
    elif key == "macos-arm64":
        _validate_macho_arm64(header)


def validate_windows_installer(header: bytes) -> int:
    """Check the installer bootstrap as strictly as a portable PE and return its machine type.
    Truncated or corrupt headers fail. A 32-bit Inno Setup installer can carry a 64-bit
    application, so check the packaged architecture separately against the full installer.
    """
    if not isinstance(header, (bytes, bytearray)) or len(header) < MIN_HEADER_BYTES:
        raise ExecutableFormatError("header is too short to validate")
    return _parse_pe(bytes(header))


# Refuse files that need a larger prefix. Clamping the read could make a partial header look
# valid.
MAX_INSPECTED_PREFIX_BYTES = 64 * 1024 * 1024


def _read_exact(read, offset: int, length: int, file_length: int) -> bytes:
    """Bounds-check a read BEFORE it happens (file length and the inspected-prefix limit),
    then require exactly *length* bytes back; a short read is a finite refusal."""
    if offset < 0 or length <= 0:
        raise ExecutableFormatError(
            f"invalid read request (offset={offset}, length={length})")
    end = offset + length
    if end > file_length:
        raise ExecutableFormatError(
            f"required bytes [{offset}, {end}) lie beyond the file length {file_length} "
            "(incomplete)")
    if end > MAX_INSPECTED_PREFIX_BYTES:
        raise ExecutableFormatError(
            f"required bytes [{offset}, {end}) exceed the inspected-prefix limit "
            f"{MAX_INSPECTED_PREFIX_BYTES}")
    data = read(offset, length)
    if not isinstance(data, (bytes, bytearray)) or len(data) != length:
        got = len(data) if isinstance(data, (bytes, bytearray)) else "non-bytes"
        raise ExecutableFormatError(
            f"short read at offset {offset}: wanted {length} bytes, got {got}")
    return bytes(data)


def _within_file(extent: int, file_length: int, what: str) -> int:
    if extent > file_length:
        raise ExecutableFormatError(
            f"{what} extends to byte {extent}, beyond the file length {file_length} (incomplete)")
    return extent


def _bounded_extent(extent: int, file_length: int, what: str) -> int:
    """An extent the validator must be given: refuse (never clamp) beyond the file or the limit."""
    _within_file(extent, file_length, what)
    if extent > MAX_INSPECTED_PREFIX_BYTES:
        raise ExecutableFormatError(
            f"{what} extends to byte {extent}, beyond the inspected-prefix limit "
            f"{MAX_INSPECTED_PREFIX_BYTES}")
    return extent


def required_prefix_length(read, key: str, file_length: int) -> int:
    """Compute the prefix needed for *key* from fixed headers via read(offset, length). Check
    each read against file_length and MAX_INSPECTED_PREFIX_BYTES first. Short reads,
    implausible counts or invalid extents raise ExecutableFormatError without clamping or
    leaking struct.error. Check a fat slice's full extent against the file separately from
    the shorter prefix for its header and commands.

    Return MIN_HEADER_BYTES for unexpected formats so validation can explain the mismatch.
    The result ranges from 64 through the smaller of file length and the inspection limit.
    """
    if key not in _ONEFILE_KEYS:
        raise ExecutableFormatError(f"unsupported onefile key {key!r}")
    if type(file_length) is not int or file_length < 0:
        raise ExecutableFormatError(
            f"file length must be a non-negative integer, got {file_length!r}")
    if file_length < MIN_HEADER_BYTES:
        raise ExecutableFormatError(
            f"file is too short to validate ({file_length} bytes < {MIN_HEADER_BYTES})")
    floor = MIN_HEADER_BYTES
    if key in ("linux-x64", "linux-arm64"):
        head = _read_exact(read, 0, _ELF_EHSIZE, file_length)
        if head[:4] != b"\x7fELF" or head[4] != 2 or head[5] not in (1, 2):
            return floor
        endian = "<" if head[5] == 1 else ">"
        e_phoff = struct.unpack_from(endian + "Q", head, 32)[0]
        e_phentsize, e_phnum = struct.unpack_from(endian + "HH", head, 54)
        if e_phnum == 0 or e_phentsize != _ELF_PHENTSIZE:
            return floor
        return _bounded_extent(max(floor, e_phoff + e_phnum * _ELF_PHENTSIZE), file_length,
                               "ELF program-header table")
    if key == "windows-x64":
        head = _read_exact(read, 0, 0x40, file_length)
        if head[:2] != b"MZ":
            return floor
        e_lfanew = struct.unpack_from("<I", head, 0x3C)[0]
        if e_lfanew < 0x40:
            return floor
        coff_end = e_lfanew + 4 + 20
        _bounded_extent(coff_end, file_length, "PE/COFF header")
        pe = _read_exact(read, e_lfanew, 24, file_length)
        if pe[:4] != b"PE\x00\x00":
            return coff_end
        nsections = struct.unpack_from("<H", pe, 6)[0]
        opt_size = struct.unpack_from("<H", pe, 20)[0]
        return _bounded_extent(coff_end + opt_size + nsections * 40, file_length,
                               "PE section table")
    # macos-arm64: fat (canonical big-endian) or thin, either byte order.
    head = _read_exact(read, 0, 8, file_length)
    magic_be = struct.unpack_from(">I", head, 0)[0]
    if magic_be == _FAT_MAGIC:
        nfat = struct.unpack_from(">I", head, 4)[0]
        if nfat == 0 or nfat > _FAT_MAX_ARCHES:
            return floor        # implausible count: the validator refuses; the table is never read
        table_end = 8 + nfat * _FAT_ARCH_SIZE
        table = _read_exact(read, 8, nfat * _FAT_ARCH_SIZE, file_length)
        for i in range(nfat):
            cputype, _sub, offset, size, _align = struct.unpack_from(
                ">iiIII", table, i * _FAT_ARCH_SIZE)
            if (cputype & 0xFFFFFFFF) != _CPU_ARM64:
                continue
            if size == 0 or offset < table_end:
                return max(floor, table_end)
            _within_file(offset + size, file_length, "fat Mach-O arm64 slice (declared member)")
            if size < 32:
                return _bounded_extent(max(floor, offset + size), file_length,
                                       "fat Mach-O arm64 slice")
            slice_head = _read_exact(read, offset, 32, file_length)
            if struct.unpack_from("<I", slice_head, 0)[0] == _MACHO_MAGIC_64:
                endian = "<"
            elif struct.unpack_from(">I", slice_head, 0)[0] == _MACHO_MAGIC_64:
                endian = ">"
            else:
                return _bounded_extent(max(floor, offset + 32), file_length,
                                       "fat Mach-O arm64 slice header")
            sizeofcmds = struct.unpack_from(endian + "I", slice_head, 20)[0]
            return _bounded_extent(max(floor, offset + min(size, 32 + sizeofcmds)), file_length,
                                   "fat Mach-O arm64 slice commands")
        return max(floor, table_end)             # no arm64 slice: the validator says so
    if magic_be == _FAT_CIGAM:
        return floor                             # non-canonical fat header: the validator refuses
    thin = _read_exact(read, 0, 32, file_length)
    if struct.unpack_from("<I", thin, 0)[0] == _MACHO_MAGIC_64:
        endian = "<"
    elif magic_be == _MACHO_MAGIC_64:
        endian = ">"
    else:
        return floor
    sizeofcmds = struct.unpack_from(endian + "I", thin, 20)[0]
    return _bounded_extent(max(floor, 32 + sizeofcmds), file_length, "Mach-O load commands")
