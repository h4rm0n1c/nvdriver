# Maxwell VBIOS population study: data of the issue

- `variants.png`: distinct byte contents of each BIT 'P' table across 56 GM107 images.
- `roms.tsv`: one row per image: SHA-256 of the file, source listing, PCI device, subsystem, version string, size, container prefix, image chain, SHA-256 of the first image.
- `tables.tsv`: one row per image and BIT 'P' pointer: the pointer, the first 8 bytes at it, the size and SHA-256 when the public layout gives a size, and the size and SHA-256 of the bytes up to the next referenced structure.

No ROM image and no table contents are here: only hashes, sizes, identifiers and 8-byte table heads. The images themselves are not redistributed.
