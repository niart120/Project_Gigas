# MXC native binding

`mxc_ffi.dll` is the unmodified x64 DLL from `bin/x64/` in [@microsoft/mxc-sdk 1.2.0](https://registry.npmjs.org/@microsoft/mxc-sdk/-/mxc-sdk-1.2.0.tgz), distributed under the accompanying [MIT license](LICENSE.md). No Node.js runtime is required. The SHA-256 check in [the binding](../_mxc.py) pins this ABI.

For an update, verify the Microsoft Authenticode signature, compare [FFI signatures and ownership](https://github.com/microsoft/mxc/tree/v1.2.0/src/ffi/mxc_ffi/src) with the binding, update the digest and license, and rerun the Windows process and installed-wheel tests. Only native BaseContainer without DACL augmentation is supported.
