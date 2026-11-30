"""Domain exceptions for Cairn."""


class CairnError(ValueError):
    """Base error for Cairn domain and source validation."""


class JournalError(CairnError):
    """Error raised for invalid journal operations or record state."""


class SourceError(CairnError):
    """Error raised when reading or verifying registered external sources."""
