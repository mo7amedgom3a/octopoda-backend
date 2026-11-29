"""Deterministic zip bundles: same files → same bytes, every run and every machine."""

import io
import zipfile

#: Fixed timestamp (the zip epoch) so a re-export is byte-identical.
_EPOCH = (1980, 1, 1, 0, 0, 0)
_MODE = 0o644 << 16


def build_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = _MODE
            archive.writestr(info, files[path].encode("utf-8"))
    return buffer.getvalue()


__all__ = ["build_zip"]
