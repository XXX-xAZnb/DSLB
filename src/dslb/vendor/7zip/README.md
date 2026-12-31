# 7-Zip vendor note

- Version: 7-Zip 26.06 (x64), downloaded from the official release links on https://www.7-zip.org/download.html (GitHub ip7z/7zip release `26.06`, MSI `7z2606-x64.msi`).
- Files bundled: `7z.exe`, `7z.dll`, `License.txt` (extracted from the official MSI; the license file ships unchanged).
- Purpose: extract CBR/RAR comic archives (RAR4/RAR5) without a system-wide 7-Zip install. 7-Zip is licensed under LGPL-2.1-or-later plus the unRAR restriction; see `License.txt` and `docs/OPEN_SOURCE.md`. It is invoked only as a separate process on user-selected local archive files.
