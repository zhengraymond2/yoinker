"""Account HTTP integration tests; only external identity/payment calls are mocked."""
import http.client
import json
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from reservation_lab.service import Service
from reservation_lab.db.storage import Store
from reservation_lab.web.server import make_server


CLAIMS = {'sub':'google-ada', 'name':'Ada Lovelace', 'email':'ada@example.test', 'email_verified':True}
WATCH = {'location':'Private Lake','start_date':'2030-06-01','end_date':'2030-06-03',
         'group_size':2,'vehicle_type':'car','vehicle_length':0}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = Service(Store(self.tmp.name + '/lab.sqlite'))
        self.env = patch.dict('os.environ', {'GOOGLE_CLIENT_ID':'client.apps.googleusercontent.com',
            'STRIPE_SECRET_KEY':'', 'STRIPE_PUBLISHABLE_KEY':'', 'APP_ORIGIN':'', 'GOOGLE_MAPS_API_KEY':''})
        self.env.start()
        self.server = make_server(self.service, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.cookie = ''
        self.csrf = ''
        self.request('GET','/home')

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.env.stop()
        self.tmp.cleanup()

    def request(self, method, path, data=None, *, csrf=True, cookie=None):
        headers = {'Cookie':self.cookie if cookie is None else cookie}
        if data is not None:
            headers['Content-Type'] = 'application/json'
            if csrf:
                headers['X-CSRF-Token'] = self.csrf
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        conn.request(method,path,json.dumps(data) if data is not None else None,headers)
        res = conn.getresponse()
        body = res.read().decode()
        values = dict(res.getheaders())
        if values.get('Set-Cookie'):
            self.cookie = values['Set-Cookie'].split(';')[0]
        match = re.search(r'<meta name="csrf-token" content="([^"]+)"',body)
        if match:
            self.csrf = match[1]
        conn.close()
        return res.status, body, values

    def login(self, claims=None):
        with patch.object(self.server.accounts,'verify_google',return_value=claims or CLAIMS):
            result = self.request('POST','/auth/google',{'credential':'verified-by-google'})
        self.assertEqual(result[0],303,result[1])
        self.request('GET','/profile')
        return result

    def test_watch_form_removes_customer_fields_and_uses_google_component(self):
        status, body, _ = self.request('GET','/home')
        self.assertEqual(status,200)
        for field in ('name','email','phone','preferences','arrival_time','payment_reference'):
            self.assertNotIn('name="'+field+'"',body)
        self.assertNotIn('Other known details',body)
        self.assertIn('g_id_signin',body)
        self.assertIn('https://accounts.google.com/gsi/client',body)
        self.assertNotIn('rwen6228@gmail.com',body)

    def test_profile_and_watch_creation_require_sign_in(self):
        self.assertEqual(self.request('GET','/profile')[0],303)
        self.assertEqual(self.request('POST','/watches',WATCH)[0],401)
        self.assertEqual(self.service.store.list('watches'),[])

    def test_google_state_cookie_does_not_hide_session_during_sign_in(self):
        self.cookie = 'g_state={"i_l":0}; ' + self.cookie
        conn = http.client.HTTPConnection('127.0.0.1',self.server.server_port)
        with patch.object(self.server.accounts,'verify_google',return_value=CLAIMS):
            conn.request('POST','/auth/google',urlencode({'credential':'google-token','csrf':self.csrf}),
                         {'Content-Type':'application/x-www-form-urlencoded','Cookie':self.cookie})
            response = conn.getresponse()
            self.assertEqual(response.status,303)
            self.assertEqual(response.getheader('Location'),'/profile')
            cookie = response.getheader('Set-Cookie').split(';')[0]
            response.read()
        conn.close()
        status, profile, _ = self.request('GET','/profile',cookie='g_state={"i_l":0}; ' + cookie)
        self.assertEqual(status,200)
        self.assertIn('Ada Lovelace',profile)
        self.assertIn('Import phone and address from Google',profile)

    def test_ambiguous_or_invalid_session_cookies_are_rejected(self):
        session = self.server.accounts.session(self.cookie)
        self.assertIsNotNone(session)
        for invalid in (self.cookie + '; ' + self.cookie, 'reservation_session=not-a-session',
                        'reservation_session=' + 'x'*129):
            self.assertIsNone(self.server.accounts.session(invalid))

    def test_login_rotates_cookie_and_uses_persistent_opaque_session(self):
        old = self.cookie
        result = self.login()
        self.assertNotEqual(self.cookie,old)
        self.assertIn('HttpOnly',result[2]['Set-Cookie'])
        self.assertIn('SameSite=Lax',result[2]['Set-Cookie'])
        self.assertNotIn('Ada',self.cookie)
        self.assertEqual(self.request('GET','/profile',cookie=old)[0],303)
        sessions = self.service.store.list('sessions')
        self.assertNotIn(self.cookie.split('=',1)[1],json.dumps(sessions))
        self.assertNotIn('sessions',self.service.snapshot())
        self.assertNotIn('accounts',self.service.snapshot())
        self.assertIn('Ada Lovelace',self.request('GET','/home')[1])
        self.assertIn('href="/profile"',self.request('GET','/home')[1])

    def test_invalid_login_and_missing_csrf_do_not_create_account(self):
        self.assertEqual(self.request('POST','/auth/google',{'credential':'bad'},csrf=False)[0],403)
        with patch.object(self.server.accounts,'verify_google',side_effect=ValueError('Invalid identity')):
            self.assertEqual(self.request('POST','/auth/google',{'credential':'bad'})[0],400)
        self.assertEqual(self.service.store.list('accounts'),[])

    def test_unverified_google_email_is_rejected(self):
        with patch.object(self.server.accounts,'verify_google',return_value=dict(CLAIMS,email_verified=False)):
            self.assertEqual(self.request('POST','/auth/google',{'credential':'bad'})[0],400)
        self.assertEqual(self.service.store.list('accounts'),[])

    def test_profile_saves_details_and_watch_uses_them(self):
        self.login()
        profile = {'name':'Ada Updated','phone':'+1 555 123 4567','address':'123 Main St, Oakland, CA',
                   'preferences':'Quiet sites','arrival_time':'16:30'}
        self.assertEqual(self.request('POST','/profile',profile)[0],303)
        self.assertEqual(self.request('POST','/watches',WATCH)[0],303)
        watch = self.service.store.list('watches')[0]
        client = self.service.store.get('clients',watch['client_id'])['details']
        for key in ('name','phone','address','arrival_time'):
            self.assertEqual(client[key],profile[key])
        self.assertEqual(client['email'],CLAIMS['email'])
        self.assertEqual(watch['preferences'],'Quiet sites')
        self.assertEqual(client['payment_reference'],'test_ok')
        self.assertTrue(watch['user_id'])
        self.assertNotIn('stripe',json.dumps(client))

    def test_profile_changes_do_not_rewrite_existing_booking_clients(self):
        self.login()
        self.request('POST','/watches',WATCH)
        watch = self.service.store.list('watches')[0]
        self.request('POST','/profile',{'name':'A new name'})
        self.assertEqual(self.service.store.get('clients',watch['client_id'])['details']['name'],CLAIMS['name'])

    def test_watch_cannot_override_profile_or_owner(self):
        self.login()
        for extra in ({'client':{'email':'attacker@example.test'}}, {'user_id':'someone-else'},
                      {'preferences':'override'}, {'payment_reference':'pm_live'}):
            self.assertEqual(self.request('POST','/watches',dict(WATCH,**extra))[0],400)
        self.assertEqual(self.service.store.list('watches'),[])

    def test_profile_rejects_identity_payment_overrides_and_invalid_fields(self):
        self.login()
        for change in ({'email':'other@example.test'}, {'stripe_customer_id':'cus_other'},
                       {'phone':'invalid!'}, {'address':'x'*1001}, {'arrival_time':'25:00'}):
            self.assertEqual(self.request('POST','/profile',change)[0],400)
        self.assertEqual(self.request('POST','/profile',{'name':'Changed'},csrf=False)[0],403)

    def test_google_email_is_a_readonly_textbox_without_a_submitted_name(self):
        self.login()
        body = self.request('GET','/profile')[1]
        self.assertIn('id="google-email"',body)
        email_input = re.search(r'<input\b[^>]*id="google-email"[^>]*>',body)
        self.assertIsNotNone(email_input)
        self.assertIn('readonly',email_input[0])
        self.assertNotIn('name="email"',body)
        self.assertIn('Managed by your Google account',body)
        self.assertIn('id="google-contact-status"',body)

    def test_address_uses_google_places_only_on_configured_profile(self):
        self.login()
        self.server.maps_api_key = 'fixture-maps-key'
        self.request('POST','/profile',{'address':'123 Saved Street'})
        status, body, headers = self.request('GET','/profile')
        self.assertEqual(status,200)
        self.assertIn('id="profile-address"',body)
        self.assertIn('value="123 Saved Street"',body)
        self.assertNotIn('<textarea name="address"',body)
        self.assertIn('/static/address.js',body)
        self.assertIn('https://maps.googleapis.com/maps/api/js?',body)
        self.assertIn('key=fixture-maps-key',body)
        self.assertIn('callback=initAddressAutocomplete',body)
        self.assertIn('https://places.googleapis.com',headers['Content-Security-Policy'])
        self.assertEqual(self.request('GET','/static/address.js')[0],200)
        home = self.request('GET','/home')[1]
        self.assertNotIn('fixture-maps-key',home)
        self.assertNotIn('/static/address.js',home)

    def test_address_remains_editable_when_maps_is_not_configured(self):
        self.login()
        body = self.request('GET','/profile')[1]
        self.assertIn('id="profile-address"',body)
        self.assertNotIn('https://maps.googleapis.com/maps/api/js',body)
        self.assertEqual(self.request('POST','/profile',{'address':'Manual address'})[0],303)
        self.assertIn('value="Manual address"',self.request('GET','/profile')[1])

    def test_home_is_scoped_to_account_and_logout_invalidates_session(self):
        self.login()
        self.request('POST','/watches',WATCH)
        saved_cookie = self.cookie
        self.assertIn('Private Lake',self.request('GET','/home')[1])
        self.assertEqual(self.request('POST','/auth/logout',{})[0],303)
        self.assertEqual(self.request('GET','/profile',cookie=saved_cookie)[0],303)
        self.request('GET','/home')
        self.login(dict(CLAIMS,sub='google-grace',name='Grace',email='grace@example.test'))
        self.assertNotIn('Private Lake',self.request('GET','/home')[1])

    def test_session_expiry_is_enforced(self):
        self.login()
        with patch.object(self.service.store,'clock',return_value=self.service.store.clock()+8*86400):
            self.assertEqual(self.request('GET','/profile')[0],303)

    def test_google_import_checks_account_and_only_imports_contacts(self):
        self.login()
        with patch('reservation_lab.accounts.google_json',side_effect=[
            {'sub':'other-google-account'}, {'phoneNumbers':[{'value':'+1 555 999 9999'}]}]):
            self.assertEqual(self.request('POST','/profile/google',{'access_token':'short-lived'})[0],400)
        with patch('reservation_lab.accounts.google_json',side_effect=[{'sub':CLAIMS['sub']},
            {'phoneNumbers':[{'value':'+1 555 999 9999'}], 'addresses':[{'formattedValue':'Google address'}]}]):
            result = self.request('POST','/profile/google',{'access_token':'short-lived'})
            self.assertEqual(result[0],200)
            self.assertTrue(json.loads(result[1])['imported'])
        body = self.request('GET','/profile')[1]
        self.assertIn('Google address',body)
        self.assertIn('+1 555 999 9999',body)
        self.assertNotIn('short-lived',json.dumps(self.service.store.list('accounts')))

    def test_google_contacts_use_canonical_phone_and_structured_address(self):
        self.login()
        with patch('reservation_lab.accounts.google_json',side_effect=[{'sub':CLAIMS['sub']},
            {'phoneNumbers':[{'value':'(555) 123-4567 ext. 5','canonicalForm':'+15551234567'}],
             'addresses':[{'streetAddress':'123 Main St','city':'Oakland','region':'CA','postalCode':'94612','country':'US'}]}]):
            result = self.request('POST','/profile/google',{'access_token':'short-lived'})
        self.assertEqual(result[0],200)
        details = json.loads(result[1])['details']
        self.assertEqual(details['phone'],'+15551234567')
        self.assertIn('123 Main St',details['address'])
        self.assertIn('94612',details['address'])
        self.assertIn('+15551234567',self.request('GET','/profile')[1])

    def test_google_contacts_leave_existing_fields_when_google_has_no_data(self):
        self.login()
        self.request('POST','/profile',{'phone':'+15551234567','address':'Saved address'})
        with patch('reservation_lab.accounts.google_json',side_effect=[{'sub':CLAIMS['sub']}, {}]):
            result = self.request('POST','/profile/google',{'access_token':'short-lived'})
        self.assertEqual(json.loads(result[1]),{'imported':False,'details':{}})
        profile = self.request('GET','/profile')[1]
        self.assertIn('Saved address',profile)
        self.assertIn('+15551234567',profile)

    def test_google_contacts_request_only_the_granted_fields(self):
        self.login()
        with patch('reservation_lab.accounts.google_json',side_effect=[{'sub':CLAIMS['sub']},
            {'phoneNumbers':[{'value':'+15551234567'}]}]) as google:
            result = self.request('POST','/profile/google',{'access_token':'short-lived','fields':['phone']})
        self.assertEqual(result[0],200)
        self.assertEqual(json.loads(result[1])['details'],{'phone':'+15551234567'})
        self.assertIn('personFields=phoneNumbers',google.call_args.args[0])
        self.assertNotIn('addresses',google.call_args.args[0])
        for fields in ([],['email'],['phone','phone'],'phone'):
            with self.subTest(fields=fields):
                self.assertEqual(self.request('POST','/profile/google',{'access_token':'short-lived','fields':fields})[0],400)

    def test_payment_setup_requires_login_consent_and_configuration(self):
        self.assertEqual(self.request('POST','/profile/payment/setup',{'consent':True})[0],401)
        self.login()
        self.assertEqual(self.request('POST','/profile/payment/setup',{'consent':False})[0],400)
        self.assertEqual(self.request('POST','/profile/payment/setup',{'consent':True})[0],503)
        self.assertIn('Apple Pay',self.request('GET','/profile')[1])

    def test_reset_preserves_profiles_and_sessions(self):
        self.login()
        self.service.reset()
        self.assertEqual(self.request('GET','/profile')[0],200)

    def test_profile_accepts_stripe_return_query_without_trusting_its_values(self):
        self.login()
        status, body, _ = self.request('GET','/profile?setup_intent=seti_forged&setup_intent_client_secret=private&redirect_status=succeeded')
        self.assertEqual(status,200)
        self.assertNotIn('private',body)
        self.assertNotIn('seti_forged',body)
        self.assertEqual(self.service.store.list('payment_methods'),[])

    def test_session_csrf_cannot_be_reused_after_login(self):
        old_csrf = self.csrf
        self.login()
        self.csrf = old_csrf
        self.assertEqual(self.request('POST','/profile',{'name':'Forged'})[0],403)

    def test_google_verifier_checks_audience_and_session_nonce(self):
        from reservation_lab.accounts import ProviderUnavailable
        from google.auth.exceptions import TransportError
        verifier = self.server.accounts.verify_google
        with patch('google.oauth2.id_token.verify_oauth2_token',return_value=dict(CLAIMS,nonce='expected')) as google:
            self.assertEqual(verifier('id-token','expected')['sub'],CLAIMS['sub'])
            self.assertEqual(google.call_args.args[2],self.server.accounts.client_id)
        for nonce in (None,'wrong'):
            with patch('google.oauth2.id_token.verify_oauth2_token',return_value=dict(CLAIMS,nonce=nonce)):
                with self.assertRaises(ValueError):
                    verifier('id-token','expected')
        with patch('google.oauth2.id_token.verify_oauth2_token',side_effect=TransportError('private error')):
            with self.assertRaises(ProviderUnavailable):
                verifier('id-token','expected')

    def test_https_origin_does_not_expose_operator_routes(self):
        with patch.dict('os.environ',{'APP_ORIGIN':'https://reservations.example.test'}):
            server = make_server(self.service,port=0)
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            for method, path in [('GET','/api/state'),('GET','/api/log'),('GET','/log'),('GET','/admin/watches'),
                                 ('POST','/reset'),('POST','/offers'),('POST','/watches/delete')]:
                conn = http.client.HTTPConnection('127.0.0.1',server.server_port)
                conn.request(method,path,headers={'Host':'reservations.example.test'})
                response = conn.getresponse()
                self.assertEqual(response.status,403,path)
                response.read()
                conn.close()
            conn = http.client.HTTPConnection('127.0.0.1',server.server_port)
            conn.request('GET','/home',headers={'Host':'reservations.example.test'})
            response = conn.getresponse()
            self.assertEqual(response.status,200)
            self.assertIn('Secure',response.getheader('Set-Cookie'))
            self.assertNotIn('href="/admin/watches"',response.read().decode())
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
