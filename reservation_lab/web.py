"""Profile-based registration plus local daemon activity and administration.

Use ``make_server(service, port=8000)`` or the web CLI. ``/home`` is the user
flow; ``/log`` shows activity and ``/admin/watches`` contains operator controls. All POST mutations require a CSRF
token, and domain/service validation remains authoritative. Replies arrive by
email; this module does not render an inbox or a local reply form.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from importlib.resources import files
import secrets
import os
from urllib.parse import parse_qs, urlsplit

from .accounts import Accounts, COOKIE, SESSION_SECONDS, ProviderUnavailable
from .payments import Payments

from .service import EMAIL_LOG_KINDS

MAX_BODY = 65536
UNCONFIGURED_MAIL = {'mode':'unconfigured','configured':False,
                     'reason':'SMTP and IMAP credentials have not been configured.'}


def _e(value):
    return escape(str(value), quote=True)


def _details(value, title='Inspect data', kind=None):
    attribute = ' data-detail-kind="' + _e(kind) + '"' if kind else ''
    return '<details' + attribute + '><summary>' + _e(title) + '</summary><pre>' + _e(json.dumps(value, indent=2)) + '</pre></details>'


def _input(name, label, value='', kind='text', extra=''):
    return f'<label>{_e(label)}<input type="{_e(kind)}" name="{_e(name)}" value="{_e(value)}" {extra}></label>'


def _form(csrf, action, contents):
    return f'<form method="post" action="{action}">{csrf}{contents}</form>'


def _mail_notice(mail, operator=False):
    # Web and worker processes may have different flags/environments. Only a
    # fresh worker heartbeat describes the transport the daemon is actually using.
    configured_mode = mail.get('configured_mode',mail.get('mode','unconfigured'))
    daemon_mode = mail.get('daemon_mode')
    last_seen = mail.get('daemon_last_seen')
    fresh = mail.get('daemon_fresh') is True
    style = 'warning'
    if fresh and daemon_mode == 'simulated':
        text = 'Daemon is running in simulated email mode. No real email is sent.'
    elif fresh and daemon_mode == 'real':
        text = 'Daemon is running with real email transport. SMTP acceptance is recorded for each sent message.'
        style = 'connected'
    elif fresh and daemon_mode == 'unconfigured':
        text = 'Daemon is running; email is not configured. Notifications remain queued.'
    elif last_seen is not None or daemon_mode is not None:
        text = 'Daemon status is stale; current email delivery status is unknown. Check that the worker is running.'
    else:
        text = 'Daemon has not been observed. Start the worker to send notifications and process email replies.'
    extra = ''
    if operator:
        configured_label = {'real':'real SMTP/IMAP','simulated':'simulated email (offline)',
                            'unconfigured':'unconfigured'}.get(configured_mode,'unconfigured')
        extra = '<p class="muted">Web configuration: ' + _e(configured_label) + '. Configuration does not prove delivery.</p>'
        if last_seen is not None:
            extra += '<p class="muted">Last daemon heartbeat: ' + _e(_timestamp(last_seen)) + '.</p>'
        if (fresh and daemon_mode == 'unconfigured') or (not fresh and configured_mode == 'unconfigured'):
            extra += '<p class="muted">Configure the mailbox locally using the README email setup, then restart the worker.</p>'
    return f'<aside class="notice {style}"><p>{_e(text)}</p>' + extra + '</aside>'


def _home(state, csrf, user=None):
    start = date.today() + timedelta(days=7)
    end = start + timedelta(days=2)
    fields = ''.join([
        _input('location','Location','Pine Lake',extra='required maxlength="120"'),
        '<div class="form-row">' + _input('start_date','Arrival',start.isoformat(),'date','required')
        + _input('end_date','Departure',end.isoformat(),'date','required') + '</div>',
        '<div class="form-row">' + _input('group_size','Guests',2,'number','min="1" max="20" required')
        + '<label>Vehicle<select name="vehicle_type"><option value="car">Car</option><option value="rv">RV</option><option value="tent">Tent</option></select></label></div>',
        _input('vehicle_length','Vehicle length (feet)',0,'number','min="0" max="60"'),
        '<p class="muted small">' + ('Your contact details and preferences come from <a href="/profile">your profile</a>.' if user
            else 'Sign in with Google above to create a watch.') + '</p>',
        '<button' + ('' if user else ' disabled') + '>Create watch</button>'
    ])
    clients = {c['id']:c.get('details',{}) for c in state['clients']}
    cards = []
    for watch in reversed(state['watches']):
        if watch.get('state') == 'deleted' or not user or watch.get('user_id') != user['id']:
            continue
        client = clients.get(watch.get('client_id'),{})
        status = watch.get('state','active').replace('_',' ')
        size = client.get('group_size',watch.get('group_size',''))
        vehicle = client.get('vehicle_type',watch.get('vehicle_type','')).upper()
        cards.append('<article class="watch"><div class="card-heading"><h3>' + _e(watch['location'])
            + '</h3><span class="badge">' + _e(status) + '</span></div><p>'
            + _e(watch.get('start_date')) + ' → ' + _e(watch.get('end_date')) + '</p><p class="muted">'
            + _e(size) + ' guests · ' + _e(vehicle) + '</p><p class="email">Updates to '
            + _e(client.get('email','No email supplied')) + '</p></article>')
    watches = ''.join(cards) or '<div class="empty"><h3>Your next trip starts here</h3><p>Create a watch and we will email you when a matching opening appears.</p></div>'
    return _mail_notice(state.get('mail',UNCONFIGURED_MAIL)) + '<div class="home-grid"><section class="panel"><h2>Create a reservation watch</h2><p class="muted">Tell us what you are looking for. We will watch for an opening and email you.</p>' + _form(csrf,'/watches',fields) + '</section><section class="watch-list"><div class="section-heading"><h2>Your watches</h2><span class="count">' + str(len(cards)) + '</span></div>' + watches + '<p class="muted small">Reservation inventory and bookings are simulated in this learning project.</p></section></div>'


def _timestamp(value):
    try:
        return datetime.fromtimestamp(value,timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    except (ValueError,TypeError,OverflowError,OSError):
        return 'Unknown time'


def _diagnostic_summary(records):
    # An allowlist prevents nested client details, serialized model history,
    # message bodies and transport credentials from leaking into the log HTML.
    fields = {'id','watch_id','offer_id','conversation_id','episode_id','event_id',
              'kind','name','status','state','reason_code','tool_calls','budget',
              'attempts','sequence','created_at','started_at','ended_at','updated_at',
              'available_at','lease_until','seconds','model_seconds','booking_id'}
    result_fields = {'status','reason_code','offer_id','booking_id','available',
                     'compatible','missing_fields','required_fields','retryable'}
    summaries = []
    for record in records:
        summary = {key:value for key,value in record.items() if key in fields}
        if isinstance(record.get('result'),dict):
            summary['result'] = {key:value for key,value in record['result'].items() if key in result_fields}
        summaries.append(summary)
    return summaries


def _email_contents(entry):
    email = entry.get('email')
    if entry.get('kind') not in EMAIL_LOG_KINDS or not isinstance(email,dict):
        return ''
    labels=[('Direction','Incoming' if email.get('direction')=='inbound' else 'Outgoing'),
            ('Status',email.get('status')),('From',email.get('from')),('To',email.get('to')),('Subject',email.get('subject'))]
    return '<details data-detail-kind="email"><summary>Email contents</summary>' + ''.join(
        '<p><strong>'+label+':</strong> '+_e(value or 'Not recorded')+'</p>' for label,value in labels
    ) + '<pre>'+_e(email.get('body',''))+'</pre></details>'


def _log(state, csrf):
    events = []
    for entry in reversed(state.get('daemon_logs',[])):
        kind = entry.get('kind','event')
        events.append('<li class="log-entry" data-event-id="' + _e(entry['id']) + '"><div class="log-meta"><time>' + _e(_timestamp(entry.get('created_at')))
            + '</time><span class="event-kind">' + _e(kind.replace('_',' ')) + '</span></div><p>'
            + _e(entry.get('message','')) + '</p>' + (_details(entry['details'],'Event details',kind='event') if entry.get('details') else '') + _email_contents(entry) + '</li>')
    activity = '<ol class="activity" id="log-events">' + ''.join(events) + '</ol><div class="empty" id="log-empty"' + (' hidden' if events else '') + '><p>No daemon activity yet. Create a watch, expose a matching opening in Admin, and keep the worker running.</p></div>'
    resume_forms = []
    for conversation in state['conversations']:
        watch = next((w for w in state['watches'] if w['id']==conversation['watch_id']),None)
        if watch and watch.get('state') != 'deleted' and conversation.get('state') in {'budget_exhausted','model_error','model_unconfigured','stopped'}:
            resume_forms.append(_form(csrf,'/resume','<input type="hidden" name="conversation_id" value="' + _e(conversation['id']) + '"><p>'
                + _e(conversation['state'].replace('_',' ')) + ' · conversation <code>' + _e(conversation['id']) + '</code></p><button class="quiet">Resume episode</button>'))
    diagnostics = ''.join(_details(_diagnostic_summary(state[key]),label) for label,key in [('Booking attempts','attempts'),('Agent episodes','episodes'),('Tool traces','traces'),('Durable jobs','jobs'),('Event history','events'),('Provider booking truth','provider_bookings')])
    return _mail_notice(state.get('mail',UNCONFIGURED_MAIL),operator=True) + '<section class="panel"><div class="section-heading"><h2>Daemon activity</h2><a class="button quiet" href="/log">Refresh log</a></div><p class="muted small"><span id="log-refresh-status" role="status">Waiting for first update</span> · Newest first · UTC · Incoming email was fetched from the mailbox by this daemon. Processing starts when the reservation agent takes the reply. Queued outgoing email is saved locally and waiting to be sent. Sent email was accepted by SMTP; it is not a guarantee of inbox delivery.</p>' + activity + '</section><details class="operator-section"><summary>State, tool traces and recovery</summary><p class="muted small">Diagnostic summaries omit client details and model history. Email contents appear in their matching incoming, processing and outgoing activity entries.</p><p><a href="/api/state">Inspect raw JSON state</a> · <a href="/api/log">Inspect JSON log</a></p>' + ''.join(resume_forms) + diagnostics + '</details>'


def _delete_button(csrf, action, key, value, label, disabled=False):
    return _form(csrf,action,'<input type="hidden" name="' + key + '" value="' + _e(value)
        + '"><button class="trash" aria-label="' + _e(label) + '" title="' + _e(label) + '"'
        + (' disabled' if disabled else '') + '><span aria-hidden="true">×</span></button>')


def _admin(state, csrf):
    start = date.today() + timedelta(days=7)
    end = start + timedelta(days=2)
    offer_form = ''.join([
        _input('location','Location','Pine Lake',extra='required'),
        '<div class="form-row">' + _input('start_date','Arrival',start.isoformat(),'date','required')
        + _input('end_date','Departure',end.isoformat(),'date','required') + '</div>',
        '<div class="form-row">' + _input('max_group_size','Maximum guests',4,'number','min="1" max="20"')
        + _input('max_vehicle_length','Maximum vehicle length (feet)',25,'number','min="0" max="60"') + '</div>',
        _input('vehicle_types','Allowed vehicles (comma separated)','tent,car,rv'),
        _input('required_fields','Vendor-required client fields','name,email,payment_reference'),
        _input('expires_after','Expires after (seconds)',3600,'number','min="1" max="31536000"'),
        '<label>Scenario<select name="scenario">' + ''.join(f'<option>{scenario}</option>' for scenario in
            ['success','unavailable','incompatible','missing_information','payment_failed','disappears','technical_error','response_lost']) + '</select></label>',
        '<button>Expose opening</button>'
    ])
    clients = {client['id']:client.get('details',{}) for client in state['clients']}
    watch_rows = []
    for watch in reversed(state['watches']):
        if watch.get('state') == 'deleted':
            continue
        client = clients.get(watch.get('client_id'),{})
        watch_rows.append('<tr><td><strong>' + _e(watch['location']) + '</strong><small class="record-id">'
            + _e(watch['id']) + '</small></td><td>' + _e(watch.get('start_date')) + '<br>'
            + _e(watch.get('end_date')) + '</td><td>' + _e(client.get('group_size',watch.get('group_size','')))
            + '</td><td>' + _e(client.get('email','No email')) + '</td><td><span class="badge">'
            + _e(watch.get('state','active').replace('_',' ').title()) + '</span></td><td>'
            + _delete_button(csrf,'/watches/delete','watch_id',watch['id'],'Delete watch for '+watch['location']) + '</td></tr>')
    watches = '<div class="table-scroll"><table><thead><tr><th>Location / watch ID</th><th>Dates</th><th>Guests</th><th>Email</th><th>Status</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>' + ''.join(watch_rows) + '</tbody></table></div>' if watch_rows else '<p class="muted">No watches. Register one on Home.</p>'
    opening_rows = []
    for offer in reversed(state['inventory']):
        active = bool(offer.get('active'))
        opening_rows.append('<tr class="opening ' + ('active' if active else 'removed') + '"><td><strong>' + _e(offer.get('location')) + '</strong><small class="record-id">'
            + _e(offer['id']) + '</small></td><td>' + _e(offer.get('start_date')) + '<br>'
            + _e(offer.get('end_date')) + '</td><td>' + _e(offer.get('max_group_size','')) + ' guests · '
            + _e(', '.join(offer.get('vehicle_types',[]))) + '</td><td><span class="badge">'
            + ('Active' if active else 'Removed') + '</span></td><td>'
            + _delete_button(csrf,'/offers/remove','offer_id',offer['id'],'Remove opening for '+str(offer.get('location','')),disabled=not active) + '</td></tr>')
    inventory = '<div class="table-scroll"><table><thead><tr><th>Location / offer ID</th><th>Dates</th><th>Limits</th><th>State</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>' + ''.join(opening_rows) + '</tbody></table></div>' if opening_rows else '<p class="muted">No openings yet.</p>'
    return '<section class="panel"><h2>Reservation watches</h2><p class="muted small">Deleting a watch stops future polling and queued reservation work. Historical records remain available in diagnostics.</p>' + watches + '</section><section class="panel"><h2>Fake provider openings</h2><p class="muted small">Inventory and bookings remain simulated. The × button removes availability.</p>' + inventory + '</section><section class="panel"><h2>Create an opening</h2><p class="muted">Fake provider control: expose an opening matching a watch to exercise polling and email.</p>' + _form(csrf,'/offers',offer_form) + '</section><details class="operator-section"><summary>Reset learning environment</summary><p>Stop the worker first. This clears watches, email records, logs, jobs and fake provider bookings.</p>' + _form(csrf,'/reset','<label class="check"><input type="checkbox" name="confirm" value="true" required>Clear this local database</label><button class="quiet">Reset scenario</button>') + '</details>'


def _profile(user, csrf, config, methods):
    if not user:
        return '<p>Sign in to view your profile.</p>'
    fields = (_input('name', 'Name', user['name'], extra='required maxlength="120" autocomplete="name"')
        + '<div><span class="muted small">Google email</span><p id="google-email">' + _e(user['email']) + '</p><small>Managed by your Google account</small></div>'
        + _input('phone', 'Phone', user.get('phone',''), 'tel', 'maxlength="40" autocomplete="tel"')
        + '<label>Address<textarea name="address" maxlength="1000" autocomplete="street-address">' + _e(user.get('address','')) + '</textarea></label>'
        + '<label>Other preferences<textarea name="preferences" maxlength="1000">' + _e(user.get('preferences','')) + '</textarea></label>'
        + _input('arrival_time', 'Preferred arrival time', user.get('arrival_time',''), 'time')
        + '<button>Save profile</button>')
    contacts = '<p class="muted small">Google sign-in supplies your name and email. Phone and address need your permission and may not be available in your Google account.</p><button type="button" class="quiet" id="google-contact-import" data-google-sub="' + _e(user['google_sub']) + '">Import phone and address from Google</button><p id="google-contact-status" role="status" aria-live="polite"></p>'
    saved = ''.join('<li>Apple Pay · ' + _e(method['brand'].title()) + ' ending ' + _e(method['last4']) + ' · expires '
        + _e(method['exp_month']) + '/' + _e(method['exp_year']) + '</li>' for method in methods)
    payment = '<p>No payment methods saved yet.</p>' if not saved else '<ul class="payment-methods">' + saved + '</ul>'
    if config.get('stripe_key'):
        payment += ('<form id="apple-pay-setup" data-publishable-key="' + _e(config['stripe_key']) + '">'
            + '<label class="check"><input type="checkbox" name="consent" required>I agree to save this payment method for future reservations.</label>'
            + '<input type="hidden" id="payment-pending" value="' + ('true' if user.get('stripe_setup_intent_id') and user.get('stripe_setup_intent_id') != user.get('stripe_setup_completed_id') else 'false') + '">'
            + '<p class="muted small">No charge now. Each reservation still needs your confirmation.</p><button>Set up Apple Pay</button></form>'
            + '<div id="apple-pay-element"></div>')
    else:
        payment += '<p class="muted">Apple Pay is not configured yet.</p>'
    payment += '<p id="payment-status" role="status" aria-live="polite">Apple Pay requires a supported browser, a card in Apple Wallet and a secure connection.</p>'
    return ('<div class="profile-grid"><section class="panel"><h2>Personal details</h2>' + contacts
        + _form(csrf, '/profile', fields) + '</section><section class="panel"><h2>Payment methods</h2>' + payment
        + '</section>' + _form(csrf, '/auth/logout', '<button class="quiet">Sign out</button>') + '</div>')


def render(service, csrf_token, notice='', page='home', *, user=None, account_config=None, payment_methods=()):
    """Render ``home``, ``log`` or ``admin/watches`` without embedding raw mail.

    Inputs are escaped before output. Diagnostics are allowlisted summaries;
    raw state requires explicitly opening the local ``/api/state`` endpoint.
    """
    account_config = account_config or {}
    pages = {'profile':('Your profile','YOUR ACCOUNT','Your profile.',
                         'Your details, preferences and saved payment methods.'),
             'home':('Reservation watches','PLAN YOUR NEXT TRIP','Watch for your next opening.',
                     'Set your dates. The next step arrives in your email.'),
             'log':('Daemon log','WORKER & DELIVERY STATUS','What is the daemon doing?',
                    'Watch creation, polling, email and booking activity in one place.'),
             'admin/watches':('Administration','WATCHES & FAKE INVENTORY','Manage watches and openings.',
                              'Create test availability and manage the watches the daemon is following.')}
    if page not in pages:
        raise ValueError('Unknown page')
    title, eyebrow, heading, subtitle = pages[page]
    state = service.snapshot()
    csrf = f'<input type="hidden" name="csrf" value="{_e(csrf_token)}">'
    content = (_profile(user, csrf, account_config, payment_methods) if page == 'profile' else
               _home(state, csrf, user) if page == 'home' else
               {'log':_log,'admin/watches':_admin}[page](state,csrf))
    nav = ''.join('<a class="' + ('selected' if page==name else '') + '" href="/' + name + '">' + label + '</a>'
                  for name,label in [('home','Home'),('log','Activity'),('admin/watches','Admin')]
                  if account_config.get('operator_enabled', True) or name == 'home')
    account_button = ('<a class="button quiet profile-button" href="/profile"><svg aria-hidden="true" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="8" r="4"/><path d="M4 22v-3a8 8 0 0 1 16 0v3"/></svg>' + _e(user['name']) + '</a>') if user else (
        '<div id="g_id_onload" data-client_id="' + _e(account_config.get('client_id',''))
        + '" data-callback="onGoogleSignIn" data-nonce="' + _e(account_config.get('nonce',''))
        + '" data-auto_prompt="false"></div><div class="g_id_signin" data-type="standard" data-text="signin" data-size="large" data-theme="outline"></div>'
        if account_config.get('client_id') else '<button class="quiet" disabled title="Google sign-in is not configured">Sign In</button>')
    script = '<script src="/static/log.js" defer></script>' if page == 'log' else ''
    script += '<script src="/static/account.js" defer></script>'
    if account_config.get('client_id'):
        script += '<script src="https://accounts.google.com/gsi/client" defer></script>'
    if page == 'profile' and account_config.get('stripe_key'):
        script += '<script src="https://js.stripe.com/v3/" defer></script><script src="/static/payment.js" defer></script>'
    meta = '<meta name="csrf-token" content="' + _e(csrf_token) + '"><meta name="google-client-id" content="' + _e(account_config.get('client_id','')) + '">'
    return '<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' + meta + '<title>' + _e(title) + ' · Reservation Lab</title><style>' + CSS + '</style>' + script + '</head><body><header><a class="brand" href="/home"><span class="brand-mark">R</span>Reservation Lab</a><nav>' + nav + '</nav><div class="account-actions">' + account_button + '</div></header><main><div class="hero"><p class="eyebrow">' + _e(eyebrow) + '</p><h1>' + _e(heading) + '</h1><p>' + _e(subtitle) + '</p></div>' + (f'<aside class="notice"><p>{_e(notice)}</p></aside>' if notice else '') + '<p id="account-status" role="status" aria-live="polite"></p>' + content + '</main><footer>Local learning project · Simulated reservation provider · No real purchases</footer></body></html>'


CSS = """
header{gap:16px;flex-wrap:wrap}header nav{margin-left:auto}.account-actions{min-height:40px;display:flex;align-items:center}.profile-button{display:flex;align-items:center;gap:8px;max-width:240px;overflow-wrap:anywhere}button:disabled{opacity:.55;cursor:default}.profile-grid{max-width:700px}.payment-methods{list-style:none;padding:0}.payment-methods li{padding:10px 0;border-bottom:1px solid #edf0e8}#apple-pay-element{margin-top:18px;min-height:44px}#account-status:empty{display:none}@media(max-width:550px){header nav{order:3;width:100%;margin:0}.account-actions{margin-left:auto}.profile-button{max-width:170px}}

:root{font:15px/1.55 system-ui,sans-serif;color:#23382f;background:#f7f8f4}*{box-sizing:border-box}body{margin:0}header,main,footer{max-width:1120px;margin:auto;padding:24px}header{display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #e1e7dc}.brand{display:flex;align-items:center;gap:10px;font-weight:650;text-decoration:none;color:#23382f}.brand-mark{display:grid;place-items:center;width:31px;height:31px;border-radius:9px;background:#315e49;color:white;font-family:Georgia,serif}nav{display:flex;gap:8px}nav a{font-size:13px;padding:7px 13px;border-radius:8px;text-decoration:none;color:#637368}nav a.selected{background:#e4ebdf;color:#284b39}.hero{padding:20px 0 24px}.eyebrow{font-size:10px;letter-spacing:1.8px;color:#63806c;font-weight:650}h1{font:42px/1.15 Georgia,serif;letter-spacing:-1px;margin:8px 0 12px}h2{font-size:19px;letter-spacing:-.25px;margin:0 0 8px}h3{font-size:16px;margin:0}.hero>p:last-child{color:#6e7e72;margin:0}.home-grid{display:grid;grid-template-columns:1.1fr 1fr;gap:28px;align-items:start}.panel,.watch,.inventory{background:white;border:1px solid #e0e7dc;border-radius:12px;padding:25px;margin-bottom:18px;overflow-wrap:anywhere}.watch-list{padding-top:5px}.watch{padding:22px}.card-heading,.section-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:14px}.section-heading h2{margin:0}.count{display:inline-grid;place-items:center;background:#e6ecdf;width:25px;height:25px;border-radius:50%;font-size:12px}.badge{display:inline-block;font-size:10px;letter-spacing:.3px;text-transform:uppercase;border-radius:12px;background:#eaf0e5;padding:4px 9px;color:#486044}.muted{color:#778477}.small,small{font-size:12px;color:#7a877c}.email{font-size:13px;color:#526952}form{display:grid;gap:14px;margin-top:20px}label{display:grid;gap:6px;color:#4b6050;font-size:12px;font-weight:550}.form-row{display:grid;grid-template-columns:1fr 1fr;gap:14px}input,select,textarea{min-width:0;width:100%;font:14px system-ui,sans-serif;color:#25392d;border:1px solid #d5dfd0;border-radius:7px;background:#fdfefa;padding:11px 12px}input:focus,select:focus,textarea:focus{outline:2px solid #b9ceb4;outline-offset:1px}textarea{min-height:85px;resize:vertical}button,.button{font:13px system-ui,sans-serif;background:#315e49;color:white;border:0;border-radius:7px;padding:11px 17px;cursor:pointer;justify-self:start;text-decoration:none}form>button{margin-top:5px}a{color:#315e49}.quiet{background:#eaf0e5;color:#395a40}.notice{background:#eef2e9;border:1px solid #e0e8d8;border-radius:9px;padding:14px 18px;margin-bottom:24px;font-size:13px}.notice p{margin:0}.notice p+p{margin-top:6px}.notice.warning{background:#fff7e6;border-color:#efe1bd;color:#77602c}.notice.connected{background:#edf4e9}.empty{padding:35px 20px;border:1px dashed #d4dfcf;border-radius:12px;text-align:center;color:#82907d}.empty h3{color:#6a7e65}.optional{font-size:12px}.optional-fields{display:grid;gap:12px;padding-top:15px}summary{cursor:pointer;color:#526c4b}pre{font:11px/1.6 ui-monospace,monospace;white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f5ee;border-radius:7px;padding:13px;max-height:400px;overflow:auto}code{font-size:12px}.operator-section{border:1px solid #dce5d6;border-radius:10px;padding:20px;margin:20px 0;background:#fcfdf9}.operator-section>summary{font-size:14px;font-weight:600}.operator-section[open]>summary{margin-bottom:20px}.activity{list-style:none;padding:0;margin:5px 0}.log-entry{border-top:1px solid #edf0e8;padding:16px 0}.log-entry>p{margin:6px 0;font-size:14px}.log-meta{display:flex;gap:14px;align-items:center;flex-wrap:wrap;font-size:10px;color:#87917f}.unread-indicator{display:inline-block;width:7px;height:7px;flex:0 0 7px;border-radius:50%;background:#e4b52c}.event-kind{text-transform:uppercase;letter-spacing:.4px;color:#6c815f}.log-entry details{font-size:11px}.table-scroll{overflow-x:auto}table{width:100%;border-collapse:collapse;font-size:12px;text-align:left}th,td{padding:12px 10px;border-bottom:1px solid #edf0e8;vertical-align:middle}th{color:#809079;font-size:10px;text-transform:uppercase;letter-spacing:.4px}.record-id{display:block;font:10px ui-monospace,monospace;color:#8a9583;max-width:180px;overflow-wrap:anywhere}td form{margin:0}.trash{padding:2px 9px;font-size:22px;line-height:1.3;background:#f5e9e4;color:#8e5447}.opening.removed{background:#f3f3f1}.opening.removed td,.opening.removed strong,.opening.removed .record-id,.opening.removed .badge,.opening.removed .trash{color:#92958f}.opening.removed .badge,.opening.removed .trash{background:#e7e8e4}.trash:disabled{opacity:.35;cursor:default}.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}.check{display:flex;align-items:center;gap:10px}.check input{width:auto}footer{font-size:11px;color:#8b9487;padding-top:36px}@media(max-width:760px){header,main,footer{padding:18px}.home-grid{grid-template-columns:1fr;gap:16px}h1{font-size:34px}.panel{padding:20px}.form-row{grid-template-columns:1fr}.brand{font-size:13px}nav a{padding:7px 9px}}
"""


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
            self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self' https://accounts.google.com/gsi/client https://js.stripe.com; connect-src 'self' https://accounts.google.com/gsi/ https://api.stripe.com https://*.stripe.com; frame-src https://accounts.google.com/gsi/ https://js.stripe.com https://hooks.stripe.com; img-src 'self' data: https://*.stripe.com; style-src 'unsafe-inline' https://accounts.google.com/gsi/style; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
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
                                    'operator_enabled':not public_origin,
                                    'stripe_key':self.server.payments.publishable_key if self.server.payments.configured else ''},
                    payment_methods=self.server.payments.methods(self.user) if self.user and self.path == '/profile' else ()))
            elif self.path in {'/static/log.js', '/static/account.js', '/static/payment.js'}:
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
                self.send(400,'Invalid input: ' + _e(str(exc)))
            except ProviderUnavailable as exc:
                self.send(503, _e(str(exc)))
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
    return server
