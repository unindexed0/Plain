class EngError(Exception):
    """A compile-time or run-time error, reported in plain English."""

    def __init__(self, message, line=None, file=None, kind="failure", *, payload=None):
        super().__init__(message)
        self.payload = payload
        self.message = message
        self.kind = kind          # what sort of thing went wrong: math, list, file, network, ... or the program's own
        self.line = line
        self.file = file
        self.token_span = None    # optional authored scalar span, for editor diagnostics only
        self.range = None         # optional exact authored sentence range in LSP UTF-16 units
        self.more = []            # the other problems found in the same program, after this one

    def report(self, default_file=""):
        """This problem and the others found with it, each with its file and line."""
        return "\n\n".join(e.one_report(default_file) for e in [self] + self.more)

    def one_report(self, default_file=""):
        import os
        file = os.path.basename(self.file or default_file)
        if self.line:
            return f"{file}, line {self.line}:\n{self.message}"
        return f"{file}:\n{self.message}" if file else self.message


class AmbiguityError(EngError):
    pass
