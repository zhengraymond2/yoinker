"""Google identity, account profiles and opaque, revocable SQLite sessions."""
import hashlib
from http.cookies import SimpleCookie, CookieError
import json
import os
import secrets
from urllib.error import URLError
from urllib.request import Request, urlopen

from .domain import clean_text, validate_client

COOKIE = 'reservation_session'
SESSION_SECONDS = 7 * 86400
PROFILE_FIELDS = {'name', 'phone', 'address', 'preferences', 'arrival_time'}


class ProviderUnavailable(RuntimeError):
    """An external account/payment service is unavailable or unconfigured."""


def google_json(url, access_token):
    try:
        request = Request(url, headers={'Authorization':'Bearer ' + access_token})
        with urlopen(request, timeout=15) as response:
            return json.load(response)
    except (URLError, OSError, ValueError) as exc:
        raise ProviderUnavailable('Google could not provide contact details. Try again or enter them below.') from exc


class Accounts:
    def __init__(self, store):
        self.store = store
        self.client_id = os.environ.get('GOOGLE_CLIENT_ID', '').strip()

    def session(self, cookie_header):
        # Google's g_state can contain unquoted JSON. Parsing the entire header
        # with SimpleCookie discards our session if that unrelated cookie comes
        # first. Parse only our cookie, and reject duplicate session cookies.
        parts = [part.strip() for part in cookie_header.split(';')
                 if part.strip().partition('=')[0] == COOKIE]
        if len(parts) != 1:
            return None
        try:
            cookies = SimpleCookie(parts[0])
            token = cookies[COOKIE].value if COOKIE in cookies else ''
        except CookieError:
            return None
        if not token or len(token) > 128:
            return None
        record = self.store.get('sessions', hashlib.sha256(token.encode()).hexdigest())
        if not record or record.get('revoked') or record['expires_at'] <= self.store.clock():
            return None
        return record

    def new_session(self, user_id=None):
        token = secrets.token_urlsafe(32)
        now = self.store.clock()
        record = {'id':hashlib.sha256(token.encode()).hexdigest(), 'user_id':user_id,
                  'csrf':secrets.token_urlsafe(32), 'nonce':secrets.token_urlsafe(32),
                  'created_at':now, 'expires_at':now + SESSION_SECONDS}
        with self.store.transaction() as conn:
            conn.execute('DELETE FROM sessions WHERE json_extract(data, \'$.expires_at\') <= ? OR json_extract(data, \'$.revoked\') = 1', (now,))
            self.store.put('sessions', record, conn)
        return token, record

    def revoke(self, session):
        if session:
            with self.store.transaction() as conn:
                conn.execute('DELETE FROM sessions WHERE id=?', (session['id'],))

    def user(self, session):
        return self.store.get('accounts', session['user_id']) if session and session.get('user_id') else None

    def verify_google(self, credential, nonce):
        if not self.client_id:
            raise ProviderUnavailable('Google sign-in has not been configured.')
        credential = clean_text(credential, 'credential', 16000)
        from google.auth.transport.requests import Request as GoogleRequest
        from google.auth.exceptions import GoogleAuthError
        from google.oauth2.id_token import verify_oauth2_token
        try:
            claims = verify_oauth2_token(credential, GoogleRequest(), self.client_id)
        except ValueError as exc:
            raise ValueError('Google sign-in could not be verified. Please try again.') from exc
        except (GoogleAuthError, OSError) as exc:
            raise ProviderUnavailable('Google sign-in is temporarily unavailable.') from exc
        if not nonce or not secrets.compare_digest(str(claims.get('nonce', '')), nonce):
            raise ValueError('Google sign-in expired. Reload this page and try again.')
        return claims

    def sign_in(self, credential, session):
        if not self.client_id:
            raise ProviderUnavailable('Google sign-in has not been configured.')
        claims = self.verify_google(credential, session['nonce'])
        subject = clean_text(claims.get('sub'), 'Google account ID', 255)
        if not subject or claims.get('email_verified') is not True:
            raise ValueError('A verified Google email address is required.')
        details = validate_client({'name':claims.get('name') or claims.get('email'), 'email':claims.get('email')})
        user_id = 'google_' + subject
        with self.store.transaction() as conn:
            user = self.store.get('accounts', user_id, conn)
            if not user:
                user = {'id':user_id, 'google_sub':subject, **details, 'phone':'', 'address':'',
                        'preferences':'', 'arrival_time':'', 'created_at':self.store.clock()}
            else:
                # Preserve the user's edited name/contact details across sign-ins.
                user['email'] = details['email']
            self.store.put('accounts', user, conn)
            conn.execute('DELETE FROM sessions WHERE id=?', (session['id'],))
        return self.new_session(user_id)

    def update(self, user, changes):
        if not isinstance(changes, dict) or set(changes) - PROFILE_FIELDS:
            raise ValueError('Only name, phone, address, preferences and arrival_time can be edited.')
        details = validate_client({key:value for key,value in changes.items() if key != 'preferences'})
        if 'name' in details and not details['name']:
            raise ValueError('Name is required.')
        if 'preferences' in changes:
            details['preferences'] = clean_text(changes['preferences'], 'preferences', 1000)
        with self.store.transaction() as conn:
            current = self.store.get('accounts', user['id'], conn)
            current.update(details)
            self.store.put('accounts', current, conn)
        return current

    def import_google(self, user, access_token, fields=None):
        field_names = {'phone':'phoneNumbers', 'address':'addresses'}
        fields = list(field_names) if fields is None else fields
        if (not isinstance(fields, list) or not fields or len(fields) > 2
                or any(not isinstance(field, str) or field not in field_names for field in fields)
                or len(set(fields)) != len(fields)):
            raise ValueError('Choose phone and/or address to import.')
        token = clean_text(access_token, 'access_token', 8000)
        if not token:
            raise ValueError('Google permission is required.')
        identity = google_json('https://openidconnect.googleapis.com/v1/userinfo', token)
        if identity.get('sub') != user['google_sub']:
            raise ValueError('Choose the Google account you used to sign in.')
        person_fields = ','.join(field_names[field] for field in fields)
        person = google_json('https://people.googleapis.com/v1/people/me?personFields=' + person_fields, token)
        changes = {}
        for source, target, field in [('phoneNumbers','phone','value'), ('addresses','address','formattedValue')]:
            if target not in fields:
                continue
            items = person.get(source, [])
            primary = next((item for item in items if item.get('metadata', {}).get('primary')), items[0] if items else {})
            value = primary.get(field)
            if target == 'phone':
                value = primary.get('canonicalForm') or value
            elif not value:
                value = ', '.join(primary[key] for key in ('streetAddress','city','region','postalCode','country') if primary.get(key))
            if value:
                changes[target] = value
        self.update(user, changes)
        return changes

    @staticmethod
    def watch_data(user, data):
        allowed = {'location', 'start_date', 'end_date', 'group_size', 'vehicle_type', 'vehicle_length'}
        if set(data) - allowed:
            raise ValueError('Watch forms accept only location, dates, guests and vehicle details.')
        client = {key:user.get(key, '') for key in ('name','email','phone','address','arrival_time')}
        # A fake provider must never receive real Stripe payment identifiers.
        client['payment_reference'] = 'test_ok'
        return dict(data, preferences=user.get('preferences', ''), client=client)
