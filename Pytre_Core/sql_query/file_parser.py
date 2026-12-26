import re
from pathlib import Path

from Pytre_Core.i18n import N_, translatable_err


class FileParser:
    def __init__(self, filename: Path = Path(), encoding: str = "utf-8"):
        self.filename: Path = filename
        self.content: str = self._read_file(encoding)

    def _read_file(self, encoding: str) -> str:
        # if filename has not been set then immediately return without error
        if self.filename == Path():
            return ""

        # the requested encoding first, then try with alternative ones as fallback
        encodings: list[str] = [encoding, *(other for other in ("utf-8", "cp1252", "ansi") if other != encoding)]

        # test all possible decoding formats
        for encoding_to_test in encodings:
            try:
                with open(self.filename, encoding=encoding_to_test) as f:
                    return f.read()
            except UnicodeDecodeError, LookupError:  # LookupError if format doesn't exist (e.g. ansi on Linux)
                pass

        msg = N_("couldn't decode the file with {encodings}")
        raise translatable_err(UnicodeError, msg, encodings=", ".join(encodings))

    def extract_header_infos(self) -> dict:
        infos = {}
        # the query's header infos: its first comment block
        regex_match = re.search(r"^\/\*[^\n]*?\n(.*?)\n^\*\/", self.content, re.MULTILINE | re.DOTALL)

        if regex_match is not None:
            for line in regex_match.group(1).splitlines():
                regex_infos = re.search(r"^([^:]*?)\s*:\s*(.*$)", line)
                if regex_infos is not None:
                    info_key = regex_infos.group(1).lower()

                    convert_to_list = ["grp_authorized", "servers"]
                    if info_key in convert_to_list:
                        info_value = [item.lower().strip() for item in regex_infos.group(2).split(",")]
                    else:
                        info_value = regex_infos.group(2)

                    infos[info_key] = info_value

        return infos

    def extract_raw_command(self) -> str:
        regex_match = re.search(r"^DECLARE[^;]*;[\s]*(.*)", self.content, re.MULTILINE | re.DOTALL)
        raw_cmd = regex_match.group(1) if regex_match is not None else self.content
        return raw_cmd
