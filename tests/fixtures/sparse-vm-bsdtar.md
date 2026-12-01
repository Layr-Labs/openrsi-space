# Sparse VM archive regression fixture

`sparse-vm-bsdtar.tar.gz` was produced with macOS bsdtar 3.5.3 / libarchive
3.7.4 using PAX format, matching the approved archive in the solver's
2026-11-16 setup report. It contains GNU sparse 1.0 headers.

The fixture is 762 bytes; SHA-256:
`ce2e6f1793bb012c5995d8a1519bdfb5ee0601dbef1bb268d24c90b33e93375c`.

Members, in order:

| Member under `sparse-vm/` | Logical contents |
| --- | --- |
| `Image` | `test kernel\n` |
| `scratch-template.ext4` | 8 MiB + 123 bytes, initially zero; `first extent\n` at offset 8192 and `second extent\n` at offset 4 MiB + 17 |
| `zero-template.ext4` | 2 MiB + 17 zero bytes |
| `trailer` | `after the sparse files\n` |

The `.ext4` names model VM disk templates; these are test bytes, not filesystems.
The first sparse file has internal and trailing holes. The second is all holes.
The final regular member checks stream alignment after sparse extraction.

To regenerate, create these files with Python `truncate`, `seek`, and `write`.
On APFS, explicitly deallocate ranges 1–4 MiB and 5–8 MiB of the scratch file
using `fcntl(F_PUNCHHOLE)`; skipped writes can otherwise allocate those ranges.
Then archive the four members in the listed order:

```sh
COPYFILE_DISABLE=1 bsdtar --format=pax --no-xattrs --no-acls --no-fflags \
  --uid 0 --gid 0 --uname root --gname root \
  -czf sparse-vm-bsdtar.tar.gz -C "$fixture_source" \
  sparse-vm/Image sparse-vm/scratch-template.ext4 \
  sparse-vm/zero-template.ext4 sparse-vm/trailer
```

Timestamps can change the compressed bytes on regeneration. Tests verify the
sparse member types, logical contents, checksums, and sparse output allocation.
