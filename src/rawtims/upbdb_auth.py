"""Qt-free browser handoff ported from UPbRPy Studio; see docs/upbdb-auth-source.md."""
from __future__ import annotations

import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

from rawtims import branding

AUTH_CALLBACK = f'{branding.URL_SCHEME}://auth/callback'


def sign_in_error(error):
    """Describe a browser outcome without echoing untrusted callback text."""
    return {
        'cancelled': 'Sign-in was cancelled in the browser.',
        'expired': 'The sign-in link has expired. Start Sign in again.',
        'orcid_required': ('No UPbDB account uses that sign-in yet. Create your account with ORCID '
                           'on the sign-in page, then link Google or GitHub on your Account page.'),
        'no_account': ('No UPbDB account uses that sign-in. Create an account on the sign-in page, '
                       'or link this sign-in to your existing account, then try again.'),
        'registration_closed': 'Account registration is closed. Ask your lab administrator for an account.',
    }.get(error, 'Sign-in could not be completed in the browser. Start Sign in again.')


class BrowserSignIn:
    """A pending sign-in binds a one-use state to the chosen server in memory."""
    def __init__(self, server):
        from rawtims.upbdb import normalize_server
        self.server = normalize_server(server)
        self.state = secrets.token_urlsafe(24)

    def url(self):
        return self.server + '/app/#/connect?' + urlencode({
            'app': branding.URL_SCHEME, 'callback': AUTH_CALLBACK, 'state': self.state})

    def consume(self, link):
        """Consume a success or error once; either outcome ends the pending sign-in."""
        state, self.state = self.state, ''
        try:
            parsed = urlsplit(link)
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
            valid = (parsed.scheme == branding.URL_SCHEME and parsed.netloc == 'auth' and parsed.path == '/callback'
                     and not parsed.fragment and set(query) in ({'code', 'state'}, {'error', 'state'})
                     and all(len(v) == 1 and v[0] for v in query.values()) and state
                     and secrets.compare_digest(query['state'][0], state))
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ValueError(f'This sign-in link is not the one {branding.APP_NAME} started. Sign in again.')
        if 'error' in query:
            raise ValueError(sign_in_error(query['error'][0]))
        return query['code'][0]


class ProcessTokenStore:
    """Automation token overlay. Never copies an environment token to the keychain."""
    def __init__(self, server, token):
        self.server, self.token = server, token

    def get(self, server):
        return self.token if server == self.server else None

    def set(self, server, token):
        if server == self.server:
            self.token = token

    def delete(self, server):
        if server == self.server:
            self.token = None
