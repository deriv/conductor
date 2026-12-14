# Third-party software

Conductor's original code is licensed under the [MIT License](LICENSE).
Dependencies and bundled third-party files retain their own licenses; the
project license does not replace those terms.

## Bundled axe-core 4.10.3

- File: `src/browser/vendor/axe.min.js`, unmodified.
- Copyright (c) 2015–2025 Deque Systems, Inc.
- License: Mozilla Public License 2.0; full text in
  [`src/browser/vendor/LICENSE`](src/browser/vendor/LICENSE).
- Corresponding source: <https://github.com/dequelabs/axe-core/tree/v4.10.3>.
- Source archive: <https://github.com/dequelabs/axe-core/archive/refs/tags/v4.10.3.tar.gz>.

The browser image includes these notices and the MPL text. Preserve axe-core's
copyright header and make its corresponding source available when redistributing
the file or an image containing it. Conductor's `axe-run.js` wrapper is separate
MIT-licensed code.

## Installed dependencies and images

Python dependencies are recorded in `uv.lock` and `slack_app/uv.lock`; browser
Node dependencies are recorded in `src/browser/package-lock.json`. Their packages
include upstream license and copyright information. Preserve that information
when redistributing an environment or container image.

PDF extraction uses [pypdfium2](https://github.com/pypdfium2-team/pypdfium2)
(Apache-2.0 or BSD-3-Clause), PDFium (BSD-style), and Pillow (MIT-CMU).
pypdfium2 wheels include PDFium's license and third-party notices. Keep the
installed distribution's license files with redistributed binaries.

Base images, operating-system packages, and tools installed by the Dockerfiles
also retain their upstream licenses. A container includes more software than
Conductor's application code; retain its packaged notices when distributing it.
