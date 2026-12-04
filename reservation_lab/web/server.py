"""Loopback HTTP server, request validation and session boundaries."""
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import os
import secrets
from urllib.parse import parse_qs, urlsplit

from ..accounts import Accounts, COOKIE, SESSION_SECONDS, ProviderUnavailable
from ..payments import Payments
from .views import render, UNCONFIGURED_MAIL

MAX_BODY = 65536


def make_server(service, host='127.0.0.1', port=8000):
    """Create a stdlib HTTP server bound to loopback only.

    Args:
        service: Shared application Service instance.
        host: ``127.0.0.1`` or ``localhost``; remote bindings are rejected.
        port: Integer 0..65535. Zero selects an ephemeral port for tests.
    """
    if host not in {'127.0.0.1','localhost'}:
        raise ValueError('host must be loopback (127.0.0.1 or localhost)')
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('port must be an integer from 0 through 65535')
    public_origin = os.environ.get('APP_ORIGIN', '').strip().rstrip('/')
    if public_origin:
        parsed = urlsplit(public_origin)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError('APP_ORIGIN must be an HTTPS origin without a path.')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # User replies and synthetic payment references stay out of access logs.

        def send(self, status, body, content_type='text/html; charset=utf-8'):
            encoded = body.encode()
            self.send_response(status)
            self.send_header('Content-Type',content_type)
            self.send_header('Content-Length',str(len(encoded)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self' https://accounts.google.com/gsi/client https://js.stripe.com https://maps.googleapis.com https://maps.gstatic.com; connect-src 'self' https://accounts.google.com/gsi/ https://api.stripe.com https://*.stripe.com https://maps.googleapis.com https://places.googleapis.com https://maps.gstatic.com; frame-src https://accounts.google.com/gsi/ https://js.stripe.com https://hooks.stripe.com; img-src 'self' data: https://*.stripe.com https://maps.googleapis.com https://maps.gstatic.com; style-src 'unsafe-inline' https://accounts.google.com/gsi/style https://fonts.googleapis.com; font-src https://fonts.gstatic.com; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.send_header('Referrer-Policy','strict-origin-when-cross-origin')
            self.send_header('Cross-Origin-Opener-Policy','same-origin-allow-popups')
            self.session_headers()
            self.end_headers()
            self.wfile.write(encoded)

        def trusted_authority(self):
            authorities = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            if self.server.server_port == 80:
                authorities.update({'127.0.0.1', 'localhost'})
            host = self.headers.get('Host', '').lower()
            origin = self.headers.get('Origin')
            origins = {'http://' + name for name in authorities}
            if public_origin:
                authorities.add(urlsplit(public_origin).netloc.lower())
                origins.add(public_origin)
            if host not in authorities or (origin and origin not in origins):
                self.close_connection = True
                self.send(403, 'Untrusted Host or Origin')
                return False
            # A public HTTPS proxy is useful for Apple Pay, but must never expose
            # the original local operator endpoints. Disable them on every Host
            # in this mode, including proxies that rewrite Host to localhost.
            path = urlsplit(self.path).path
            if public_origin and path in {'/log','/admin/watches','/api/log','/api/state',
                                          '/watches/delete','/offers','/offers/remove','/resume','/reset'}:
                self.close_connection = True
                self.send(403, 'Operator routes are disabled while APP_ORIGIN is configured.')
                return False
            self.session = self.server.accounts.session(self.headers.get('Cookie', ''))
            self.user = self.server.accounts.user(self.session)
            return True

        def session_headers(self):
            if getattr(self, 'new_cookie', None):
                self.send_header('Set-Cookie', COOKIE + '=' + self.new_cookie + '; Path=/; HttpOnly; SameSite=Lax; Max-Age='
                    + str(SESSION_SECONDS) + ('; Secure' if public_origin else ''))

        def ensure_session(self):
            if not self.session:
                self.new_cookie, self.session = self.server.accounts.new_session()

        def require_user(self):
            if not self.user:
                self.send(401, 'Sign in with Google to continue.')
                return False
            return True

        def redirect(self, destination):
            self.send_response(303)
            self.send_header('Location',destination)
            self.send_header('Content-Length','0')
            self.send_header('Cache-Control','no-store')
            self.session_headers()
            self.end_headers()

        def do_GET(self):
            if not self.trusted_authority():
                return
            self.path = urlsplit(self.path).path
            if self.path == '/':
                self.redirect('/home')
            elif self.path == '/profile' and not self.user:
                self.redirect('/home')
            elif self.path in {'/home', '/log', '/admin/watches', '/profile'}:
                self.ensure_session()
                self.send(200,render(service,self.session['csrf'],page=self.path[1:],user=self.user,
                    account_config={'client_id':self.server.accounts.client_id, 'nonce':self.session['nonce'],
                                    'maps_key':self.server.maps_api_key,
                                    'operator_enabled':not public_origin,
                                    'stripe_key':self.server.payments.publishable_key if self.server.payments.configured else ''},
                    payment_methods=self.server.payments.methods(self.user) if self.user and self.path == '/profile' else ()))
            elif self.path in {'/static/log.js', '/static/account.js', '/static/payment.js', '/static/address.js'}:
                self.send(200,files('reservation_lab').joinpath(self.path[1:]).read_text(), 'text/javascript; charset=utf-8')
            elif self.path == '/api/log':
                state = service.snapshot()
                self.send(200,json.dumps({'events':list(reversed(state.get('daemon_logs',[]))),
                    'mail':state.get('mail',UNCONFIGURED_MAIL)}),'application/json')
            elif self.path == '/api/state':
                self.send(200,json.dumps(service.snapshot(),indent=2),'application/json')
            else:
                self.send(404,'Not found')

        def do_POST(self):
            if not self.trusted_authority():
                return
            if self.path not in {'/watches','/watches/delete','/offers','/offers/remove','/resume','/reset',
                                 '/auth/google','/auth/logout','/profile','/profile/google',
                                 '/profile/payment/setup','/profile/payment/complete'}:
                self.close_connection = True
                self.send(404,'Not found')
                return
            try:
                length = int(self.headers.get('Content-Length','0'))
                if length < 0 or length > MAX_BODY:
                    self.close_connection = True
                    self.send(413,'Request body exceeds 65536 bytes')
                    return
                raw = self.rfile.read(length).decode('utf-8')
                is_json = self.headers.get('Content-Type','').split(';')[0] == 'application/json'
                if is_json:
                    data = json.loads(raw)
                    if not isinstance(data,dict):
                        raise ValueError('Request JSON must be an object')
                    token = self.headers.get('X-CSRF-Token','')
                else:
                    parsed = parse_qs(raw,keep_blank_values=True,strict_parsing=True)
                    if any(len(v)!=1 for v in parsed.values()):
                        raise ValueError('Duplicate form fields are not allowed')
                    data = {k:v[0] for k,v in parsed.items()}
                    token = data.pop('csrf','')
                expected = self.session['csrf'] if self.session else self.server.csrf_token
                if not secrets.compare_digest(str(token),expected):
                    self.send(403,'Missing or invalid CSRF token')
                    return
                if self.path == '/auth/google':
                    if not self.session:
                        self.send(403, 'Reload the sign-in page before signing in.')
                        return
                    self.only(data, {'credential'})
                    self.new_cookie, self.session = self.server.accounts.sign_in(data.get('credential'), self.session)
                    self.redirect('/profile')
                    return
                if self.path in {'/watches', '/auth/logout', '/profile', '/profile/google',
                                 '/profile/payment/setup', '/profile/payment/complete'}:
                    if not self.require_user():
                        return
                if self.path == '/auth/logout':
                    self.only(data, set())
                    self.server.accounts.revoke(self.session)
                    self.new_cookie, self.session = self.server.accounts.new_session()
                    self.redirect('/home')
                    return
                if self.path == '/profile':
                    self.server.accounts.update(self.user, data)
                    self.redirect('/profile')
                    return
                if self.path == '/profile/google':
                    self.only(data, {'access_token','fields'})
                    details = self.server.accounts.import_google(self.user, data.get('access_token'), data.get('fields'))
                    self.send(200, json.dumps({'imported':bool(details), 'details':details}), 'application/json')
                    return
                if self.path == '/profile/payment/setup':
                    self.only(data, {'consent'})
                    if data.get('consent') is not True:
                        raise ValueError('Agree to save your payment method before continuing.')
                    self.send(200, json.dumps(self.server.payments.start(self.user)), 'application/json')
                    return
                if self.path == '/profile/payment/complete':
                    self.only(data, set())
                    self.server.payments.finish(self.user)
                    self.send(200, '{"saved":true}', 'application/json')
                    return
                self.mutate(self.path,data,is_json)
                self.redirect('/home' if self.path == '/watches' else '/admin/watches' if self.path in {'/offers','/offers/remove','/watches/delete','/reset'} else '/log')
            except (ValueError,TypeError,KeyError,UnicodeError,json.JSONDecodeError) as exc:
                self.send(400,'Invalid input: ' + escape(str(exc), quote=True))
            except ProviderUnavailable as exc:
                self.send(503, escape(str(exc), quote=True))
            except Exception as exc:
                # Provider exceptions can contain keys, request IDs and payloads.
                # Only Stripe SDK errors are translated; programmer errors surface.
                from stripe import StripeError
                if not isinstance(exc, StripeError):
                    raise
                self.send(502, 'Apple Pay setup is temporarily unavailable. Please try again.')

        def mutate(self,path,data,is_json):
            if path == '/watches':
                if not is_json:
                    data['group_size'] = int(data['group_size'])
                    data['vehicle_length'] = int(data['vehicle_length'])
                service.create_watch(self.server.accounts.watch_data(self.user, data), user_id=self.user['id'])
            elif path == '/watches/delete':
                self.only(data,{'watch_id'})
                service.delete_watch(data['watch_id'])
            elif path == '/offers':
                if not is_json:
                    data['max_group_size'] = int(data['max_group_size'])
                    data['max_vehicle_length'] = int(data['max_vehicle_length'])
                    data['vehicle_types'] = [v.strip() for v in data['vehicle_types'].split(',') if v.strip()]
                    data['required_fields'] = [v.strip() for v in data['required_fields'].split(',') if v.strip()]
                    seconds = int(data.pop('expires_after'))
                    if not 1 <= seconds <= 31536000:
                        raise ValueError('expires_after must be between 1 and 31536000 seconds')
                    data['expires_at'] = service.store.clock() + seconds
                service.provider.expose(data)
            elif path == '/offers/remove':
                self.only(data,{'offer_id'})
                service.provider.remove(data['offer_id'])
            elif path == '/resume':
                self.only(data,{'conversation_id'})
                service.resume(data['conversation_id'])
            elif path == '/reset':
                self.only(data,{'confirm'})
                confirmed = data.get('confirm') is True if is_json else data.get('confirm') == 'true'
                if not confirmed:
                    raise ValueError('confirm=true is required to reset (a boolean for JSON)')
                service.reset()
            else:
                raise ValueError('Unknown action')

        @staticmethod
        def only(data,allowed):
            if set(data)-allowed:
                raise ValueError('Unknown fields: ' + ', '.join(sorted(set(data)-allowed)))
    server = ThreadingHTTPServer((host,port),Handler)
    server.csrf_token = secrets.token_urlsafe(32)
    server.accounts = Accounts(service.store)
    server.payments = Payments(service.store)
    server.maps_api_key = os.environ.get('GOOGLE_MAPS_API_KEY', '').strip()
    return server
