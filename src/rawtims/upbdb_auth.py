"""Qt-free browser handoff ported from UPbRPy Studio; see docs/upbdb-auth-source.md."""
from __future__ import annotations

import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

from rawtims import branding

AUTH_CALLBACK = f'{branding.URL_SCHEME}://auth/callback'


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
        try:
            parsed = urlsplit(link)
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True)
            valid = (parsed.scheme == branding.URL_SCHEME and parsed.netloc == 'auth' and parsed.path == '/callback'
                     and not parsed.fragment and set(query) == {'code', 'state'}
                     and all(len(v) == 1 and v[0] for v in query.values()) and self.state
                     and secrets.compare_digest(query['state'][0], self.state))
        except (ValueError, TypeError):
            valid = False
        if not valid:
            raise ValueError(f'This sign-in link is not the one {branding.APP_NAME} started. Sign in again.')
        self.state = ''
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
