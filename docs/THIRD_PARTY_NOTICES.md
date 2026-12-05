# Third-party notices

OCIProxy's original code is Copyright (c) 2026 ChainFire Labs LLC and
licensed under MIT. Dependencies, bundled libraries and base-image components
retain their own licenses and copyright notices; they are not relicensed MIT.

## Locked Python runtime dependencies

These versions were reviewed from hash-verified Linux x86-64 Python 3.13 wheels.
Full license texts and original copyright notices are in `third_party/licenses/python/`.
The accompanying `third_party/python-inventory.json` records wheel checksums,
license-file checksums and exact upstream source URLs/checksums.
The UI inventory is restricted to the packages shipped by the UI.

| Package | Version | License expression |
| --- | --- | --- |
| anyio | 4.15.1 | MIT |
| certifi | 2026.10.19 | MPL-2.0 |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.0 | BSD-3-Clause |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| idna | 3.20 | BSD-3-Clause |
| pycparser | 3.11 | BSD-3-Clause |
| PyYAML | 6.0.3 | MIT |
| starlette | 1.7.0 | BSD-3-Clause |
| typing_extensions | 4.16.0 | PSF-2.0 |
| uvicorn | 0.53.0 | BSD-3-Clause |

## certifi: MPL-2.0 source availability

The unmodified certifi package and its Mozilla CA bundle remain available under
MPL-2.0. The full license is in `third_party/licenses/python/certifi-2026.10.19/LICENSE`.
Source for the exact distributed version is available at:

https://files.pythonhosted.org/packages/a6/bd/1436c50cc46699de0230fbaacc1d1de7bfec413176099949e9d5112e88f2/certifi-2026.10.19.tar.gz

SHA-256: `035c1e85572b141bf1c3a3eff0e33a8eb74917522f2559075ff8d2fea780a1ae`.

The installed `.py` files and CA data also remain readable in the container at
`/app/site-packages/certifi/`; this project does not modify them. If you modify
MPL-covered files, preserve their MPL license and make those modified files
available to recipients. The MIT license does not restrict these rights.

## Container base image

Both images inherit Google Distroless Python 3 / Debian 13
(`gcr.io/distroless/python3-debian13:nonroot`). The base is pinned by tag, so
each rebuild picks up Debian security updates and the exact package versions
can differ between releases.
Python, Debian libraries and Distroless have separate license terms, including
GPL/LGPL-covered components. Preserve `/usr/share/doc/*/copyright`,
`/usr/share/common-licenses/`, Python's license and installed dependency
`.dist-info` directories. Do not describe the entire image as MIT-only.

Project license and notices are in `/usr/share/licenses/ociproxy/`.
Dependency wheel notices also remain in `/app/site-packages/*.dist-info/`.
See the repository's [license review](LICENSE_REVIEW.md) for exact base-image review scope and
source-distribution requirements before publishing container binaries.

## Native code and Rust source inventory

The proxy's cryptography wheel includes native code and statically linked
OpenSSL; PyYAML includes LibYAML. Supplemental native notices are in
`third_party/licenses/native/`. `third_party/rust-inventory.json` and
`third_party/licenses/rust/` preserve the upstream licenses from cryptography's
complete source Cargo.lock, including build-time crates; this is deliberately
broader than a proven list of compiled runtime crates. Crate archives were
verified against Cargo.lock checksums. This inventory does not establish the
complete contents of every platform's wheel; see [license review](LICENSE_REVIEW.md).

`third_party/licenses/base/` preserves notices extracted from the reviewed
amd64 base-image layers. They supplement the originals retained in the image.
