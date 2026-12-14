"""Layer: Infrastructure
Responsibility: Detect linked filesystem paths across supported platforms.
Dependencies: Standard library filesystem APIs.
"""

import stat
from pathlib import Path


def is_linked(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )
