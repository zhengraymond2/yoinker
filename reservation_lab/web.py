"""Loopback-only learning UI. All mutations require a per-server CSRF token.

Use ``make_server(service, port=8000)`` for embedding or the ``web`` CLI command.
POST endpoints accept JSON objects (X-CSRF-Token header) or ordinary HTML forms
(hidden csrf field). Domain and service validation remain authoritative.
"""
from __future__ import annotations

from datetime import date, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 65536


def _e(value):
    return escape(str(value), quote=True)


def _details(value):
    return '<details><summary>Inspect data</summary><pre>' + _e(json.dumps(value, indent=2)) + '</pre></details>'


def _input(name, label, value='', kind='text', extra=''):
    return f'<label>{_e(label)}<input type="{_e(kind)}" name="{_e(name)}" value="{_e(value)}" {extra}></label>'


def render(service, csrf_token, notice=''):
    """Render an escaped snapshot with watch, provider, inbox and history controls."""
    state = service.snapshot()
    csrf = f'<input type="hidden" name="csrf" value="{_e(csrf_token)}">'
    start = date.today() + timedelta(days=7)
    end = start + timedelta(days=2)
    def form(action, contents):
        return f'<form method="post" action="{action}">{csrf}{contents}</form>'
    watch_form = ''.join([
        _input('location','Location','Pine Lake',extra='required maxlength="120"'),
        _input('start_date','Arrival date',start.isoformat(),'date','required'),
        _input('end_date','Departure date',end.isoformat(),'date','required'),
        _input('group_size','People',2,'number','min="1" max="20" required'),
        '<label>Vehicle<select name="vehicle_type"><option>tent</option><option>car</option><option>rv</option></select></label>',
        _input('vehicle_length','Vehicle length (feet)',0,'number','min="0" max="60"'),
        _input('name','Client name','Sam Learner'), _input('email','Email','sam@example.test','email'),
        _input('payment_reference','Synthetic payment reference','test_ok'),
        '<label>Other preferences<textarea name="preferences" maxlength="1000"></textarea></label>',
        '<button>Create watch</button>'
    ])
    offer_form = ''.join([
        _input('location','Location','Pine Lake',extra='required'),
        _input('start_date','Arrival date',start.isoformat(),'date','required'),
        _input('end_date','Departure date',end.isoformat(),'date','required'),
        _input('max_group_size','Maximum people',4,'number','min="1" max="20"'),
        _input('vehicle_types','Allowed vehicles (comma separated)','tent,car,rv'),
        _input('max_vehicle_length','Maximum vehicle length (feet)',25,'number','min="0" max="60"'),
        _input('required_fields','Vendor-required client fields','name,email,payment_reference'),
        _input('expires_after','Expires after (seconds)',3600,'number','min="1" max="31536000"'),
        '<label>Deterministic scenario<select name="scenario">' + ''.join(f'<option>{s}</option>' for s in
            ['success','unavailable','incompatible','missing_information','payment_failed','disappears','technical_error','response_lost']) + '</select></label>',
        '<button>Expose opening</button>'
    ])
    watches = ''.join(f'<article><h3>{_e(w["location"])}</h3><p>{_e(w.get("start_date"))} → {_e(w.get("end_date"))} · {_e(w.get("state"))}</p>{_details(w)}</article>' for w in state['watches']) or '<p>No watches yet.</p>'
    inventory = ''.join(f'<article><h3>{_e(o.get("location"))}</h3><p>{_e(o.get("start_date"))} → {_e(o.get("end_date"))}</p>{_details(o)}' + form('/offers/remove',f'<input type="hidden" name="offer_id" value="{_e(o["id"])}"><button class="quiet">Remove opening</button>') + '</article>' for o in state['inventory']) or '<p>No provider openings.</p>'
    conversations = []
    for c in state['conversations']:
        messages = [m for m in state['messages'] if m['conversation_id']==c['id']]
        thread = ''.join(f'<div class="message {_e(m.get("status"))}"><span class="badge">{_e(m.get("status", "")).title()} · {_e(m.get("direction"))}</span><p>{_e(m.get("body"))}</p></div>' for m in messages)
        watch = next(w for w in state['watches'] if w['id']==c['watch_id'])
        read_only = watch.get('state') in {'booking','confirmed','outcome_unknown'}
        edit_fields = '<p class="notice">This watch has a submitted or completed booking. Follow-up replies are read-only; details and authorization are preserved.</p>' if read_only else (
            '<label>Changed client details (JSON object, optional)<textarea name="client_updates" placeholder=\'{"phone":"+1 555 010 0123"}\'></textarea></label>'
            '<label class="check"><input type="checkbox" name="authorize" value="true">Authorize booking this offer using the current details</label>'
            '<small>Text alone, including “book it,” does not authorize a reservation. Leaving this unchecked revokes earlier authorization. Editing details requires fresh authorization and validation.</small>')
        reply_form = form('/reply',f'<input type="hidden" name="conversation_id" value="{_e(c["id"])}"><input type="hidden" name="offer_id" value="{_e(c["offer_id"])}">'
            '<label>Your reply<textarea name="text" required maxlength="5000" placeholder="Ask a question or provide the missing information"></textarea></label>'
            + edit_fields + '<button>Send local reply</button>')
        resume = form('/resume',f'<input type="hidden" name="conversation_id" value="{_e(c["id"])}"><button class="quiet">Resume recoverable episode</button>')
        conversations.append(f'<article><h3>Thread <code>{_e(c["id"])}</code></h3><p>Conversation: <strong>{_e(c.get("state"))}</strong> · selected offer <code>{_e(c["offer_id"])}</code></p>{thread}{reply_form}{resume}{_details(c)}</article>')
    history = ''.join(f'<article><h3>{_e(label)}</h3>{_details(state[key])}</article>' for label,key in
        [('Booking attempts','attempts'),('Agent episodes','episodes'),('Tool traces','traces'),('Event history','events'),('Durable jobs','jobs'),('Provider booking truth','provider_bookings'),('Client details','clients'),('Selected offer snapshots','offers')])
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Reservation Lab</title><style>' + CSS + '</style></head><body><header><p class="eyebrow">LOCAL AGENT LEARNING PROJECT</p><h1>Reservation Lab</h1><p>Simulated provider · Simulated email · No real purchases</p><nav><a href="#watches">Watches</a><a href="#inventory">Provider</a><a href="#inbox">Inbox</a><a href="#history">History & traces</a><a href="/api/state">JSON state</a></nav></header><main>' + (f'<p class="notice">{_e(notice)}</p>' if notice else '') + '<p class="notice">Keep one worker running. Queued messages remain pending until the worker marks them Delivered. Refresh this page to see updates.</p><section id="watches"><h2>Reservation watches</h2><div class="grid"><article><h3>Create a watch</h3>' + form('/watches',watch_form) + '</article><div>' + watches + '</div></div></section><section id="inventory"><h2>Fake provider controls</h2><div class="grid"><article><h3>Expose an opening</h3>' + form('/offers',offer_form) + '</article><div>' + inventory + '</div></div></section><section id="inbox"><h2>Local inbox</h2><p><span class="badge queued">Queued</span> = outbox pending worker delivery. <span class="badge delivered">Delivered</span> = visible simulated email. <span class="badge">Received</span> = your local reply.</p>' + (''.join(conversations) or '<p>No threads yet. Create a watch and expose a matching opening, then let the worker poll.</p>') + '</section><section id="history"><h2>State, events & tool traces</h2><div class="grid">' + history + '</div></section><section><h2>Reset this learning environment</h2><p>Clears all watches, messages, jobs, traces, provider inventory and bookings. Stop the worker before resetting.</p>' + form('/reset','<label class="check"><input type="checkbox" name="confirm" value="true" required>Clear this local database</label><button class="quiet">Reset scenario</button>') + '</section></main><footer>Use synthetic payment references beginning with test_. The worker uses a real tool-calling model only when configured; --scripted is a software demonstration.</footer></body></html>'


CSS = '''
:root{font:15px/1.55 system-ui,sans-serif;color:#23333d;background:#f4f6f3}*{box-sizing:border-box}body{margin:0}header,main,footer{max-width:1150px;margin:auto;padding:28px}header{padding-top:48px}h1{font-size:42px;letter-spacing:-1.8px;margin:4px 0}h2{font-size:25px;margin-top:36px}h3{font-size:17px;margin-top:0}.eyebrow{font-size:11px;letter-spacing:2px;color:#367260}nav{display:flex;gap:20px;flex-wrap:wrap;margin-top:22px}a{color:#276858}article{background:white;border:1px solid #dce4dd;border-radius:12px;padding:22px;margin-bottom:16px;overflow-wrap:anywhere}.grid{display:grid;grid-template-columns:1fr 1fr;gap:20px;align-items:start}form{display:grid;gap:12px}label{display:grid;gap:5px;color:#42544b;font-size:13px}input,select,textarea{font:inherit;border:1px solid #cbd7cd;border-radius:6px;padding:9px;width:100%;background:#fcfdfb}textarea{min-height:70px;resize:vertical}button{font:inherit;padding:10px 16px;background:#285f4f;border:0;border-radius:7px;color:white;cursor:pointer;justify-self:start;margin-top:4px}.quiet{background:#e6ece8;color:#315347}.check{display:flex;align-items:center;gap:8px}.check input{width:auto}.message{padding:12px 14px;background:#f2f5f2;border-radius:8px;margin:12px 0}.message p{white-space:pre-wrap;margin:8px 0}.badge{font-size:11px;border-radius:20px;background:#e7eaf0;padding:4px 8px}.queued,.queued .badge{background:#fff0cc}.delivered,.delivered .badge{background:#ddf0e2}small{color:#718176}pre{font:12px/1.5 ui-monospace,monospace;overflow:auto;max-height:420px;background:#f3f5f2;padding:12px}summary{cursor:pointer;font-size:13px;color:#4c7363;margin:12px 0}.notice{padding:13px 18px;background:#e7eee4;border-radius:8px}footer{font-size:12px;color:#607364}@media(max-width:750px){.grid{grid-template-columns:1fr}header,main,footer{padding:20px}h1{font-size:34px}}
'''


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
            self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(encoded)

        def trusted_authority(self):
            authorities = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            if self.server.server_port == 80:
                authorities.update({'127.0.0.1', 'localhost'})
            host = self.headers.get('Host', '').lower()
            origin = self.headers.get('Origin')
            if host not in authorities or (origin and origin not in {'http://' + name for name in authorities}):
                self.close_connection = True
                self.send(403, 'Untrusted Host or Origin')
                return False
            return True

        def do_GET(self):
            if not self.trusted_authority():
                return
            if self.path == '/':
                self.send(200,render(service,self.server.csrf_token))
            elif self.path == '/api/state':
                self.send(200,json.dumps(service.snapshot(),indent=2),'application/json')
            else:
                self.send(404,'Not found')

        def do_POST(self):
            if not self.trusted_authority():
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
                if not secrets.compare_digest(str(token),self.server.csrf_token):
                    self.send(403,'Missing or invalid CSRF token')
                    return
                self.mutate(self.path,data,is_json)
                self.send_response(303)
                self.send_header('Location','/')
                self.send_header('Content-Length','0')
                self.end_headers()
            except (ValueError,TypeError,KeyError,UnicodeError,json.JSONDecodeError) as exc:
                self.send(400,'Invalid input: ' + _e(str(exc)))

        def mutate(self,path,data,is_json):
            if path == '/watches':
                if not is_json:
                    client = {key:data.pop(key) for key in ['name','email','payment_reference'] if data.get(key)}
                    for key in ['name','email','payment_reference']:
                        data.pop(key,None)
                    data['client'] = client
                    data['group_size'] = int(data['group_size'])
                    data['vehicle_length'] = int(data['vehicle_length'])
                service.create_watch(data)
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
            elif path == '/reply':
                self.only(data,{'conversation_id','text','client_updates','authorize','offer_id'})
                updates = data.get('client_updates',{} if is_json else '')
                if not is_json:
                    updates = json.loads(updates) if updates.strip() else {}
                authorize = data.get('authorize',False)
                if not is_json:
                    authorize = authorize == 'true'
                if type(authorize) is not bool:
                    raise ValueError('authorize must be a boolean')
                service.reply(data['conversation_id'],data['text'],client_updates=updates,
                              authorize=authorize,offer_id=data.get('offer_id'))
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
    return server
