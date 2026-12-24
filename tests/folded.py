"""Many combinations in one test: every one runs, and a failure names the ones that broke."""


def check_every(combinations, check, shown=12):
    ran, broken = 0, []
    for combination in combinations:
        ran += 1
        try:
            check(*combination)
        except Exception as error:
            reason = (str(error).splitlines() or [type(error).__name__])[0]
            broken.append(f"{'/'.join(map(str, combination))}: {reason[:200]}")
    assert ran, "there was nothing to check"
    more = [f"and {len(broken) - shown} more"] if len(broken) > shown else []
    assert not broken, "\n".join([f"{len(broken)} of {ran} combinations failed", *broken[:shown], *more])
