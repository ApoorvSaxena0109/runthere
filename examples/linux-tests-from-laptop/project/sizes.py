def human(n):
    """1536 -> '1.5 KiB'."""
    for unit in ("B", "KiB", "MiB"):
        if n <= 1024:  # bug: 1024 should move on to the next unit
            break
        n /= 1024
    return f"{n:g} {unit}"
