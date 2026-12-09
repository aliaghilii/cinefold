"""Guard the license of every runtime dependency.

CineFold is MIT. The only non-MIT/BSD/Apache runtime dependencies we
deliberately accept are guessit (LGPL-3.0-or-later, used unmodified),
certifi (MPL-2.0, unmodified), Pillow (MIT-CMU, unmodified) and
customtkinter (CC0-1.0, unmodified). pymediainfo is MIT and its bundled
MediaInfo library is BSD-2-Clause; both are compatible with MIT. Adding any
other license requires an explicit decision and an update to
THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import importlib.metadata as metadata

RUNTIME_PACKAGES = [
    "guessit",
    "rebulk",
    "requests",
    "charset-normalizer",
    "idna",
    "urllib3",
    "certifi",
    "pillow",
    "customtkinter",
    "darkdetect",
    "babelfish",
    "python-dateutil",
    "tzdata",
    "pymediainfo",
]

#: Packages whose license is an explicit, documented exception.
LICENSE_EXCEPTIONS = {
    "guessit": "LGPL-3.0-or-later",
    "certifi": "MPL-2.0",
    "pillow": "MIT-CMU",
    "customtkinter": "Creative Commons Zero v1.0 Universal",
}

ALLOWED_BASE_LICENSES = {"MIT", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0"}


def _license_of(package: str) -> str | None:
    meta = metadata.metadata(package)
    return meta.get("License-Expression") or meta.get("License")


def test_runtime_dependency_licenses_are_allowed() -> None:
    for package in RUNTIME_PACKAGES:
        license_name = _license_of(package)
        assert license_name is not None, f"{package} has no license metadata"
        if package in LICENSE_EXCEPTIONS:
            assert license_name == LICENSE_EXCEPTIONS[package], (
                f"{package} license changed: {license_name!r} "
                f"(expected {LICENSE_EXCEPTIONS[package]!r})"
            )
        else:
            assert license_name in ALLOWED_BASE_LICENSES, (
                f"{package} has a disallowed license: {license_name!r}"
            )


def test_guessit_is_the_only_lgpl_runtime_dependency() -> None:
    lgpl = [package for package in RUNTIME_PACKAGES if "LGPL" in (_license_of(package) or "")]
    assert lgpl == ["guessit"]
