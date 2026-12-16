# Copyright (C) 2011 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

import logging

from acoustid import const

logger = logging.getLogger(__name__)


ERROR_UNKNOWN_FORMAT = 1
ERROR_MISSING_PARAMETER = 2
ERROR_INVALID_FINGERPRINT = 3
ERROR_INVALID_APIKEY = 4
ERROR_INTERNAL = 5
ERROR_INVALID_USER_APIKEY = 6
ERROR_INVALID_UUID = 7
ERROR_INVALID_DURATION = 8
ERROR_INVALID_BITRATE = 9
ERROR_INVALID_FOREIGNID = 10
ERROR_INVALID_MAX_DURATION_DIFF = 11
ERROR_NOT_ALLOWED = 12
ERROR_SERVICE_UNAVAILABLE = 13
ERROR_TOO_MANY_REQUESTS = 14
ERROR_INVALID_MUSICBRAINZ_ACCESS_TOKEN = 15
ERROR_INSECURE_REQUEST = 16
ERROR_UNKNOWN_APPLICATION = 17
ERROR_FINGERPRINT_NOT_FOUND = 18
ERROR_REQUEST_TOO_LARGE = 19
ERROR_INVALID_PARAMETER = 20
ERROR_USER_KEY_REQUIRED = 21

error_name_by_code = {}
for name, value in list(globals().items()):
    if name.startswith("ERROR_"):
        name = name[6:].lower()
        error_name_by_code[value] = name


class WebServiceError(Exception):
    status = 400

    @property
    def code_name(self) -> str:
        return error_name_by_code.get(self.code, "unknown")

    def __init__(self, code: int, message: str) -> None:
        self.code = code
        self.message = message


class UnknownFormatError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = 'unknown format "%s"' % (name,)
        WebServiceError.__init__(self, ERROR_UNKNOWN_FORMAT, message)


class MissingParameterError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = 'missing required parameter "%s"' % (name,)
        WebServiceError.__init__(self, ERROR_MISSING_PARAMETER, message)
        self.parameter = name


class UserKeyRequiredError(MissingParameterError):
    """A lookup without a user key, once lookups require one.

    Its own code, so a client can tell "ask the user to connect" from a bug
    in its request. The message stays the one MissingParameterError gives:
    clients written before the code existed match on it.
    """

    def __init__(self) -> None:
        MissingParameterError.__init__(self, "user")
        self.code = ERROR_USER_KEY_REQUIRED


class InvalidFingerprintError(WebServiceError):
    def __init__(self) -> None:
        message = "invalid fingerprint"
        WebServiceError.__init__(self, ERROR_INVALID_FINGERPRINT, message)


class InvalidAPIKeyError(WebServiceError):
    def __init__(self) -> None:
        message = "invalid API key"
        WebServiceError.__init__(self, ERROR_INVALID_APIKEY, message)


class InvalidUserAPIKeyError(WebServiceError):
    def __init__(self) -> None:
        message = 'invalid user API key ("User with the API key does not exist")'
        WebServiceError.__init__(self, ERROR_INVALID_USER_APIKEY, message)


class InternalError(WebServiceError):
    status = 500

    def __init__(self) -> None:
        message = "internal error"
        WebServiceError.__init__(self, ERROR_INTERNAL, message)


class InvalidUUIDError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = 'parameter "%s" is not a valid UUID' % (name,)
        WebServiceError.__init__(self, ERROR_INVALID_UUID, message)
        self.parameter = name


class InvalidForeignIDError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = (
            'parameter "%s" is not a valid foreign ID, it must be in the format vendor:id'
            % (name,)
        )
        WebServiceError.__init__(self, ERROR_INVALID_FOREIGNID, message)
        self.parameter = name


class InvalidDurationError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = 'parameter "%s" must be a positive integer' % (name,)
        WebServiceError.__init__(self, ERROR_INVALID_DURATION, message)
        self.parameter = name


class InvalidBitrateError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = 'parameter "%s" must be a positive integer' % (name,)
        WebServiceError.__init__(self, ERROR_INVALID_BITRATE, message)
        self.parameter = name


class InvalidMaxDurationDiffError(WebServiceError):
    def __init__(self, name: str) -> None:
        message = 'parameter "%s" must be between %d and %d' % (
            name,
            1,
            const.FINGERPRINT_MAX_ALLOWED_LENGTH_DIFF,
        )
        WebServiceError.__init__(self, ERROR_INVALID_MAX_DURATION_DIFF, message)
        self.parameter = name


class NotAllowedError(WebServiceError):
    def __init__(self) -> None:
        message = "not allowed"
        WebServiceError.__init__(self, ERROR_NOT_ALLOWED, message)


class SubmissionsNotAcceptedError(WebServiceError):
    status = 403

    def __init__(self) -> None:
        message = (
            "submissions from this application are not accepted, "
            "contact us at https://acoustid.org/contact"
        )
        WebServiceError.__init__(self, ERROR_NOT_ALLOWED, message)


class ServiceUnavailable(WebServiceError):
    status = 503

    def __init__(self) -> None:
        message = "service currently unavailable, try again later"
        WebServiceError.__init__(self, ERROR_SERVICE_UNAVAILABLE, message)


class TooManyRequests(WebServiceError):
    status = 429

    def __init__(self, rate) -> None:
        message = "rate limit (%f requests per second) exceeded, try again later" % rate
        WebServiceError.__init__(self, ERROR_TOO_MANY_REQUESTS, message)


class TooManyLinkRequestsError(WebServiceError):
    status = 429

    def __init__(self) -> None:
        message = "too many link requests, try again later"
        WebServiceError.__init__(self, ERROR_TOO_MANY_REQUESTS, message)


class InvalidParameterError(WebServiceError):
    def __init__(self, name: str, reason: str) -> None:
        message = 'parameter "%s" %s' % (name, reason)
        WebServiceError.__init__(self, ERROR_INVALID_PARAMETER, message)
        self.parameter = name


class InvalidMusicBrainzAccessTokenError(WebServiceError):
    def __init__(self) -> None:
        message = "invalid MusicBrainz access token"
        WebServiceError.__init__(self, ERROR_INVALID_MUSICBRAINZ_ACCESS_TOKEN, message)


class InsecureRequestError(WebServiceError):
    def __init__(self) -> None:
        message = "only requests over HTTPS are allowed here"
        WebServiceError.__init__(self, ERROR_INSECURE_REQUEST, message)


class UnknownApplicationError(WebServiceError):
    def __init__(self) -> None:
        message = "unknown application"
        WebServiceError.__init__(self, ERROR_UNKNOWN_APPLICATION, message)


class FingerprintNotFoundError(WebServiceError):
    status = 404

    def __init__(self) -> None:
        message = "fingerprint not found"
        WebServiceError.__init__(self, ERROR_FINGERPRINT_NOT_FOUND, message)


class RequestTooLargeError(WebServiceError):
    status = 413

    def __init__(self) -> None:
        message = "request too large"
        WebServiceError.__init__(self, ERROR_REQUEST_TOO_LARGE, message)
