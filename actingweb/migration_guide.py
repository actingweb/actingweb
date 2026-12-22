"""Where the migration guides are, for the library's messages.

A message that tells a reader to act names a section of a guide through
:func:`guide_section`, so renaming a guide is one edit here and
``tests/test_migration_guide.py`` can check that every quoted section is a
heading of that guide. The URL is what a ``pip`` user can open; the path is
the file in the source tree.
"""

_DOCS = "https://actingweb.readthedocs.io/en/latest/docs/migration"

#: Release to (source path, URL) of its migration guide.
GUIDES: dict[str, tuple[str, str]] = {
    "4.0": ("docs/migration/v4.0.rst", f"{_DOCS}/v4.0.html"),
    "4.1": ("docs/migration/v4.1.rst", f"{_DOCS}/v4.1.html"),
    "4.2": ("docs/migration/v4.2.rst", f"{_DOCS}/v4.2.html"),
}

GUIDE_PATH, GUIDE_URL = GUIDES["4.0"]


def guide_section(title: str, release: str = "4.0") -> str:
    """``title`` as a pointer into ``release``'s guide, for an error or log
    message."""
    _path, url = GUIDES[release]
    which = (
        "the migration guide" if release == "4.0" else f"the {release} migration guide"
    )
    return f'{which}, "{title}" ({url})'
