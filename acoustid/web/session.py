# Copyright (C) 2026 Lukas Lalinsky
# Distributed under the MIT license, see the LICENSE file for details.

"""Signed session cookies, as JSON, still reading the old pickled ones.

Cookies used to be pickled, a format left over from python-openid keeping
objects in the session. Unpickling only ever sees payloads whose signature
checked out, but a leaked secret would turn every cookie into code run on
the web pods. New cookies are Flask's default tagged JSON. Pickled ones are
still read, so nobody is signed out by the switch, and are re-issued as JSON.
"""

import datetime
import pickle

from flask import Flask, Request
from flask.sessions import SecureCookieSession, SecureCookieSessionInterface
from itsdangerous import BadPayload, BadSignature

SESSION_LIFETIME = datetime.timedelta(days=90)

# The lifetime pickled cookies were issued under, Flask's default then. Kept
# for them, so one that had already expired is not brought back.
LEGACY_SESSION_LIFETIME = datetime.timedelta(days=31)


class LegacySessionInterface(SecureCookieSessionInterface):
    # TODO(2027-01-01): remove, with the fallback in open_session below. No
    # pickled cookie is issued after the deploy that added this (2026-11-30),
    # and the ones from before expire LEGACY_SESSION_LIFETIME after their last
    # save.
    serializer = pickle  # type: ignore[assignment]


class SessionInterface(SecureCookieSessionInterface):
    legacy = LegacySessionInterface()

    def open_session(self, app: Flask, request: Request) -> SecureCookieSession | None:
        try:
            return super().open_session(app, request)
        except BadPayload:
            # Signed by us, but not JSON. Flask's open_session only catches
            # BadSignature, which a bad payload is not.
            pass
        return self.open_legacy_session(app, request)

    def open_legacy_session(
        self, app: Flask, request: Request
    ) -> SecureCookieSession | None:
        signer = self.legacy.get_signing_serializer(app)
        if signer is None:
            return None
        value = request.cookies.get(self.get_cookie_name(app))
        if not value:
            return self.session_class()
        max_age = int(LEGACY_SESSION_LIFETIME.total_seconds())
        try:
            data = signer.loads(value, max_age=max_age)
        except BadSignature:
            return self.session_class()
        session = self.session_class(data)
        if "id" in session:
            # Signed in before sessions were permanent: from now on it
            # renews with use like any other sign-in.
            session.permanent = True
        # Saved even if nothing changes, to be re-issued as JSON.
        session.modified = True
        return session
