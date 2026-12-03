"""Remove only the obsolete local inner-VPN health wait from a copied wrapper."""
import re
from pathlib import PurePosixPath

def without_inner_vpn_wait(source):
    lines = source.splitlines(keepends=True)
    headers = [index for index, line in enumerate(lines) if re.match(r"\s*(while|until)\b", line)]
    if len(headers) != 1:raise ValueError("Exactly one inspected startup wait is required")
    start = headers[0]
    header = lines[start].strip()
    if not (re.search(r"\bcurl\b", header) and re.search(r"(?:127\.0\.0\.1|localhost):(?:8000|9999)\b", header)
            and header.endswith("do")):
        raise ValueError("Startup wait must target the obsolete local VPN health endpoint")
    endings = [index for index in range(start + 1, len(lines)) if lines[index].strip() == "done"]
    if len(endings) != 1:raise ValueError("Nested or ambiguous shell loops are unsupported")
    end = endings[0]
    for line in lines[start + 1:end]:
        value = line.strip()
        if not value or value.startswith("#"):continue
        if re.fullmatch(r"sleep [0-9]+(?:\.[0-9]+)?", value):continue
        if re.fullmatch(r'''echo\s+(?:"[^$`"\\]*"|'[^']*')(?:\s+>&2)?''', value):continue
        raise ValueError("The wait body contains more than logging and sleep")
    code = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if not code:raise ValueError("Preserve the inspected argument-driven final executable")
    final = code[-1]
    entry = re.fullmatch(r'exec\s+(/[A-Za-z0-9_./-]+)\s+"\$@"', final)
    safe_entry = entry is not None and '..' not in PurePosixPath(entry.group(1)).parts
    if final != 'exec "$@"' and not safe_entry:
        raise ValueError("Preserve the inspected argument-driven final executable")
    result = "".join(lines[:start]) + '# Internet is protected by the required host Double VPN guard.\n:\n' + "".join(lines[end + 1:])
    return result
