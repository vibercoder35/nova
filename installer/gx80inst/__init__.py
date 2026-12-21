"""GX80 first-time installer (shared core).

Takes a clean Panasonic DMC-GX80 on official firmware 1.2 to the project's modified firmware
(v1.2 + project public key + SD loader v6), exactly as installed on the owner's camera.
All low-level camera access goes through the project's existing scripts in the repository root.
"""
import sys as _sys

_sys.dont_write_bytecode = True   # never leave .pyc files next to the project scripts
__version__ = "1.0.1-rc.1"

EXIT_OK = 0
EXIT_VERIFY = 1      # a hash, read-back or camera-state check failed
EXIT_START = 2       # cannot start: bad arguments, missing prerequisite, no camera
EXIT_REFUSED = 3     # camera is not a supported target (model, region, firmware version, battery)
EXIT_WRITE = 4       # a write step failed part-way
EXIT_ABORTED = 5     # the user said no


class InstallerError(Exception):
    def __init__(self, msg: str, code: int = EXIT_START):
        super().__init__(msg)
        self.code = code
