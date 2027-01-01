"""Cross-platform libusb-1.0 backend resolution (Linux Docker & macOS Homebrew)."""

from __future__ import annotations

import os
from functools import lru_cache

import usb.backend.libusb1

_MACOS_CANDIDATES = (
    "/opt/homebrew/lib/libusb-1.0.dylib",
    "/usr/local/lib/libusb-1.0.dylib",
)

_LINUX_CANDIDATES = (
    "/usr/lib/x86_64-linux-gnu/libusb-1.0.so.0",
    "/usr/lib/aarch64-linux-gnu/libusb-1.0.so.0",
    "/usr/lib/libusb-1.0.so.0",
    "/lib/x86_64-linux-gnu/libusb-1.0.so.0",
    "/lib/aarch64-linux-gnu/libusb-1.0.so.0",
)


@lru_cache(maxsize=1)
def get_libusb_backend():
    """Return a usable pyusb libusb1 backend, probing common system library paths if needed."""
    backend = usb.backend.libusb1.get_backend()
    if backend is not None:
        return backend

    env_path = os.environ.get("CELLHUB_LIBUSB_PATH", "").strip()
    candidates = ([env_path] if env_path else []) + list(_MACOS_CANDIDATES) + list(_LINUX_CANDIDATES)
    for path in candidates:
        if path and os.path.exists(path):
            backend = usb.backend.libusb1.get_backend(find_library=lambda _name, p=path: p)
            if backend is not None:
                return backend

    raise RuntimeError(
        "Unable to load libusb-1.0 shared library. "
        "Install libusb-1.0-0 (Linux) or `brew install libusb` (macOS), "
        "or set CELLHUB_LIBUSB_PATH."
    )
