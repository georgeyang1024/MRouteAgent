"""Windows child processes without a console window (ADR 0137).

A service without a console that spawns a console program gets a visible
console window for it — the flashing black window. One pure function builds
the `subprocess` creation flags that keep it hidden; every spawn site in the
service passes them on Windows through its own `IS_WINDOWS` check (each
module's flag is the existing test monkeypatch surface).
"""

import subprocess


def hidden_creationflags(group: bool = False) -> int:
    """`CREATE_NO_WINDOW`, plus `CREATE_NEW_PROCESS_GROUP` when `group`.

    `getattr` only, so importing on any platform works and the value is 0
    where the constants do not exist (POSIX). Never `DETACHED_PROCESS`:
    together with `CREATE_NO_WINDOW` it hides nothing (ADR 0065). The
    function does not judge the platform; the caller does.
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if group:
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return flags
