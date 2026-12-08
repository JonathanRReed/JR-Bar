"""Delete portions of a failing sequence while the same failure persists."""


def shrink(trace, reproduces):
    divisions = 2
    while len(trace) >= 2:
        width = max(1, len(trace) // divisions)
        for start in range(0, len(trace), width):
            candidate = trace[:start] + trace[start + width:]
            if candidate and reproduces(candidate):
                trace = candidate
                divisions = max(2, divisions - 1)
                break
        else:
            if divisions >= len(trace):
                break
            divisions = min(len(trace), 2 * divisions)
    return trace
