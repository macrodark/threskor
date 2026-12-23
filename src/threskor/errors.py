"""Error types shared by every module. Each module reports its own failures with these types."""


class ThreskorError(Exception):
    """A failure that stops the current command but never crashes other modules."""

    exit_code = 1


class PackageError(ThreskorError):
    exit_code = 3


class LicenseBlocked(ThreskorError):
    exit_code = 4


class ConfigError(ThreskorError):
    exit_code = 5


class AppleError(ThreskorError):
    exit_code = 6


class StateError(ThreskorError):
    exit_code = 7


class StorageError(ThreskorError):
    exit_code = 9


class AssignmentRejected(ThreskorError):
    """A bot tried to operate on an application that is not assigned to it."""

    exit_code = 10
