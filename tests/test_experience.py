from workflow_support import poll_and_notify, create_watch_and_prepare, reply_traces, prepare_initial_events
from reservation_lab.clients.mail import SimulatedMailTransport
"""HTTP boundary and evaluation-report tests; these do not measure LLM quality."""
import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from reservation_lab.db.storage import Store
from reservation_lab.service import Service
from reservation_lab.web.server import make_server
from reservation_lab.evals import grade, run_evals, load_cases


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = Service(Store(self.tmp.name + '/lab.sqlite'), mail_transport=SimulatedMailTransport())
        self.server = make_server(self.service, port=0)
        self.user = {'id':'google_http_fixture','google_sub':'http_fixture','name':'HTTP Learner',
                     'email':'learner@example.test','phone':'','address':'','preferences':'','arrival_time':''}
        self.service.store.put('accounts',self.user)
        token, session = self.server.accounts.new_session(self.user['id'])
        self.cookie = 'reservation_session=' + token
        self.server.csrf_token = session['csrf']
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        conn.request(method, path, body=body, headers={'Cookie':self.cookie, **(headers or {})})
        response = conn.getresponse()
        result = response.status, response.read().decode()
        conn.close()
        return result

    def test_routes_separate_watch_registration_from_daemon_controls(self):
        self.assertEqual(self.request('GET', '/')[0], 303)
        status, home = self.request('GET', '/home')
        self.assertEqual(status, 200)
        self.assertIn('Create a reservation watch', home)
        self.assertNotIn('name="email"', home)
        self.assertNotIn('sam@example.test', home)
        self.assertNotIn('Local inbox', home)
        self.assertNotIn('action="/reply"', home)
        self.assertNotIn('action="/offers"', home)
        status, log = self.request('GET', '/log')
        self.assertEqual(status, 200)
        self.assertIn('Daemon activity', log)
        self.assertIn('simulated email', log)
        self.assertNotIn('action="/offers"', log)
        self.assertNotIn('action="/reply"', log)
        status, admin = self.request('GET','/admin/watches')
        self.assertEqual(status,200)
        self.assertIn('Fake provider',admin)
        self.assertIn('action="/offers"',admin)
        self.assertNotIn('action="/reply"',admin)

    def test_local_reply_endpoint_is_removed(self):
        headers={'Content-Type':'application/json','X-CSRF-Token':self.server.csrf_token}
        before=self.service.snapshot()
        status,body=self.request('POST','/reply',json.dumps({'conversation_id':'unused','text':'Book it'}),headers)
        self.assertEqual(status,404)
        self.assertEqual(body,'Not found')
        self.assertEqual(self.service.snapshot(),before)

    def test_removed_openings_have_muted_rows_and_remain_visible(self):
        offer=self.service.provider.expose({'location':'Gray Lake','start_date':'2030-06-01','end_date':'2030-06-02'})
        self.assertIn('<tr class="opening active">',self.request('GET','/admin/watches')[1])
        self.service.provider.remove(offer['id'])
        admin=self.request('GET','/admin/watches')[1]
        self.assertIn('<tr class="opening removed">',admin)
        self.assertIn(offer['id'],admin)
        self.assertIn('Removed',admin)
        self.assertIn('title="Remove opening for Gray Lake" disabled',admin)

    def test_log_refresh_is_scoped_and_receives_new_activity(self):
        status, log = self.request('GET','/log')
        self.assertEqual(status,200)
        self.assertIn('src="/static/log.js"',log)
        self.assertIn('Waiting for first update',log)
        self.assertNotIn('Updates every second',log)
        self.assertIn('id="log-events"',log)
        for path in ('/home','/admin/watches'):
            self.assertNotIn('/static/log.js',self.request('GET',path)[1])
        status, script = self.request('GET','/static/log.js')
        self.assertEqual(status,200)
        self.assertIn('setInterval(refresh, 1000)',script)
        self.assertIn("fetch('/api/log'",script)
        before=json.loads(self.request('GET','/api/log')[1])['events']
        event=self.service.store.log('watch_created','Fresh activity <script>unsafe</script>')
        after=json.loads(self.request('GET','/api/log')[1])['events']
        self.assertNotIn(event['id'],[row['id'] for row in before])
        self.assertEqual(after[0]['id'],event['id'])
        self.assertEqual(after[0]['message'],'Fresh activity <script>unsafe</script>')

    def test_sent_email_contents_are_readable_and_escaped(self):
        original=self.service.snapshot
        email={'to':'recipient@example.test','subject':'Opening <script>bad()</script>',
               'body':'First line\n<script>body()</script>'}
        def snapshot():
            return dict(original(),daemon_logs=[{'id':'sent','kind':'email_sent',
                'message':'Email accepted by SMTP server','created_at':1000,
                'details':{'message_id':'m1'},'email':email}])
        with patch.object(self.service,'snapshot',snapshot):
            status,body=self.request('GET','/log')
        self.assertEqual(status,200)
        self.assertIn('Email contents',body)
        self.assertIn('recipient@example.test',body)
        self.assertIn('Opening &lt;script&gt;bad()&lt;/script&gt;',body)
        self.assertIn('First line\n&lt;script&gt;body()&lt;/script&gt;',body)
        self.assertNotIn('<script>body()</script>',body)
        self.assertIn('data-detail-kind="email"',body)
        self.assertIn('data-detail-kind="event"',body)
        for kind in ('email_received','email_queued','email_processing_started','email_processing_completed',
                     'email_delivery_failed','email_delivery_unknown'):
            def lifecycle_snapshot():
                result=snapshot()
                result['daemon_logs'][0]['kind']=kind
                result['daemon_logs'][0]['email']=dict(email,direction='inbound',status='Fetched from mailbox',
                    **{'from':'sender@example.test'})
                return result
            with self.subTest(kind=kind), patch.object(self.service,'snapshot',lifecycle_snapshot):
                body=self.request('GET','/log')[1]
                self.assertIn('Email contents',body)
                self.assertIn('body()&lt;/script&gt;',body)
                self.assertNotIn('<script>body()</script>',body)
                self.assertIn('sender@example.test',body)
                self.assertIn('Incoming',body)

    def test_log_events_are_readable_recent_first_and_escaped(self):
        original = self.service.snapshot
        def snapshot():
            return dict(original(), daemon_logs=[
                {'id':'first','kind':'watch_created','message':'Watch created for Pine Lake',
                 'created_at':1000,'details':{'watch_id':'w1'}},
                {'id':'second','kind':'email_sent','message':'Sent email <script>bad()</script>',
                 'created_at':1001,'details':{'message_id':'m1'}}],
                mail={'mode':'real','configured':True,'reason':'SMTP and IMAP configured'})
        with patch.object(self.service,'snapshot',snapshot):
            status, body = self.request('GET','/log')
            self.assertEqual(status,200)
            self.assertLess(body.index('Sent email'),body.index('Watch created for Pine Lake'))
            self.assertIn('1970-01-01',body)
            self.assertIn('Sent email was accepted by SMTP',body)
            self.assertIn('&lt;script&gt;',body)
            self.assertNotIn('<script>bad()</script>',body)
            status, data = self.request('GET','/api/log')
            self.assertEqual(status,200)
            self.assertEqual(json.loads(data)['events'][0]['id'],'second')

    def test_mail_banner_uses_fresh_daemon_mode_instead_of_web_configuration(self):
        original=self.service.snapshot
        def snapshot():
            return dict(original(),mail={'mode':'real','configured_mode':'real','configured':True,
                'reason':'Credentials present','daemon_mode':'simulated','daemon_fresh':True,
                'daemon_last_seen':1000,'daemon_reason':'Explicit offline transport'})
        with patch.object(self.service,'snapshot',snapshot):
            for path in ('/home','/log'):
                status,body=self.request('GET',path)
                self.assertEqual(status,200)
                self.assertIn('Daemon is running in simulated email mode',body)
                self.assertIn('No real email is sent',body)
                self.assertNotIn('Notifications and follow-up questions arrive by email',body)
            self.assertIn('Web configuration: real SMTP/IMAP',self.request('GET','/log')[1])
        def opposite():
            return dict(original(),mail={'mode':'unconfigured','configured_mode':'unconfigured',
                'configured':False,'reason':'No credentials in web process',
                'daemon_mode':'real','daemon_fresh':True,'daemon_last_seen':1000,
                'daemon_reason':'SMTP and IMAP configured'})
        with patch.object(self.service,'snapshot',opposite):
            body=self.request('GET','/log')[1]
            self.assertIn('Daemon is running with real email transport',body)
            self.assertIn('Web configuration: unconfigured',body)
            self.assertNotIn('Email is not configured. Watches are saved',body)
        def waiting():
            return dict(original(),mail={'mode':'real','configured_mode':'real','configured':True,
                'reason':'Web credentials present','daemon_mode':'unconfigured','daemon_fresh':True,
                'daemon_last_seen':1000,'daemon_reason':'No credentials in worker process'})
        with patch.object(self.service,'snapshot',waiting):
            body=self.request('GET','/log')[1]
            self.assertIn('Daemon is running; email is not configured',body)
            self.assertIn('Notifications remain queued',body)
            self.assertIn('Web configuration: real SMTP/IMAP',body)

    def test_mail_banner_distinguishes_stale_daemon_from_not_observed(self):
        original=self.service.snapshot
        status={'mode':'real','configured_mode':'real','configured':True,
                'reason':'Credentials present','daemon_mode':'real','daemon_fresh':False,
                'daemon_last_seen':1000,'daemon_reason':'Configured'}
        with patch.object(self.service,'snapshot',lambda:dict(original(),mail=status)):
            body=self.request('GET','/log')[1]
            self.assertIn('Daemon status is stale',body)
            self.assertIn('delivery status is unknown',body)
            self.assertNotIn('Daemon is running with real email transport',body)
            self.assertIn('1970-01-01',body)
        status=dict(status,daemon_mode=None,daemon_last_seen=None)
        with patch.object(self.service,'snapshot',lambda:dict(original(),mail=status)):
            body=self.request('GET','/log')[1]
            self.assertIn('Daemon has not been observed',body)
            self.assertNotIn('Daemon status is stale',body)
            self.assertNotIn('Daemon is running with real email transport',body)

    def test_successful_mutations_redirect_to_their_own_route(self):
        headers={'Content-Type':'application/json','X-CSRF-Token':self.server.csrf_token,'Cookie':self.cookie}
        watch={'location':'Lake','start_date':'2030-06-01','end_date':'2030-06-02',
               'group_size':2}
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port)
        conn.request('POST','/watches',json.dumps(watch),headers)
        response=conn.getresponse()
        self.assertEqual((response.status,response.getheader('Location')),(303,'/home'))
        response.read();conn.close()
        conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port)
        conn.request('POST','/offers',json.dumps({k:v for k,v in watch.items() if k in {'location','start_date','end_date'}}),headers)
        response=conn.getresponse()
        self.assertEqual((response.status,response.getheader('Location')),(303,'/admin/watches'))
        response.read();conn.close()

    def test_admin_lists_watch_and_opening_rows_with_accessible_delete_buttons(self):
        watch = create_watch_and_prepare(self.service,{'location':'Row Lake','start_date':'2030-06-01',
            'end_date':'2030-06-02','group_size':2,'client':{'email':'row@example.test'}})
        offer = self.service.provider.expose({'location':'Row Lake','start_date':'2030-06-01',
            'end_date':'2030-06-02'})
        status, admin = self.request('GET','/admin/watches')
        self.assertEqual(status,200)
        self.assertIn('action="/watches/delete"',admin)
        self.assertIn('aria-label="Delete watch for Row Lake"',admin)
        self.assertIn('aria-label="Remove opening for Row Lake"',admin)
        self.assertIn(watch['id'],admin)
        self.assertIn(offer['id'],admin)
        self.assertIn('row@example.test',admin)
        self.assertIn('Active',admin)
        self.service.provider.remove(offer['id'])
        self.assertIn('Removed',self.request('GET','/admin/watches')[1])
        watch['state']='deleted'
        self.service.store.put('watches',watch)
        self.assertNotIn('row@example.test',self.request('GET','/admin/watches')[1])
        self.assertNotIn('row@example.test',self.request('GET','/home')[1])

    def test_delete_watch_requires_csrf_and_routes_to_service(self):
        data=json.dumps({'watch_id':'w1'})
        self.assertEqual(self.request('POST','/watches/delete',data,{'Content-Type':'application/json'})[0],403)
        headers={'Content-Type':'application/json','X-CSRF-Token':self.server.csrf_token}
        with patch.object(self.service,'delete_watch',create=True) as delete:
            conn=http.client.HTTPConnection('127.0.0.1',self.server.server_port)
            conn.request('POST','/watches/delete',data,headers)
            response=conn.getresponse()
            self.assertEqual((response.status,response.getheader('Location')),(303,'/admin/watches'))
            response.read();conn.close()
            delete.assert_called_once_with('w1')
        self.assertEqual(self.request('POST','/watches/delete','{"watch_id":"w1","unknown":1}',headers)[0],400)

    def test_log_diagnostics_do_not_embed_client_mail_or_credential_values(self):
        secret='test_distinct_private_payment_reference'
        body_secret='private message body not for daemon page'
        self.service.store.put('attempts',{'id':'a1','status':'confirmed','client':{'payment_reference':secret},
            'result':{'status':'confirmed','reason_code':'booking_confirmed'}})
        self.service.store.put('provider_bookings',{'id':'b1','offer_id':'o1','status':'confirmed',
            'client':{'payment_reference':secret,'password':'private-password'}})
        self.service.store.put('traces',{'id':'t1','name':'make_booking',
            'arguments':{'client':{'payment_reference':secret},'message':body_secret},
            'result':{'status':'confirmed','reason_code':'booking_confirmed','details':secret}})
        self.service.store.put('episodes',{'id':'e1','state':'confirmed',
            'history':[{'text':body_secret,'output':json.dumps({'payment_reference':secret})}],
            'configuration':{'password':'private-password'}})
        status, log = self.request('GET','/log')
        self.assertEqual(status,200)
        for private in (secret,body_secret,'private-password'):
            self.assertNotIn(private,log)
        self.assertIn('make_booking',log)
        self.assertIn('booking_confirmed',log)
        self.assertIn('/api/state',log)

    def test_json_rejects_wrong_type_and_unknown_fields(self):
        headers = {'Content-Type':'application/json', 'X-CSRF-Token':self.server.csrf_token}
        status, body = self.request('POST', '/watches', '[]', headers)
        self.assertEqual(status, 400)
        self.assertIn('object', body)
        status, _ = self.request('POST', '/watches', '{"unknown":true}', headers)
        self.assertEqual(status, 400)

    def test_csrf_origin_and_oversized_body_are_rejected(self):
        self.assertEqual(self.request('POST', '/reset', '{}', {'Content-Type':'application/json'})[0],403)
        headers = {'Content-Type':'application/json', 'X-CSRF-Token':self.server.csrf_token,
                   'Origin':'https://outside.example'}
        self.assertEqual(self.request('POST', '/reset', '{}', headers)[0],403)
        headers.pop('Origin')
        self.assertEqual(self.request('POST', '/reset', 'x'*65537, headers)[0],413)

    def test_reset_requires_json_boolean_true_and_preserves_invalid_requests(self):
        watch = {'location':'Pine Lake','start_date':'2030-06-01','end_date':'2030-06-02',
                 'group_size':2,'vehicle_type':'tent','vehicle_length':0,'client':{}}
        create_watch_and_prepare(self.service,watch)
        headers = {'Content-Type':'application/json','X-CSRF-Token':self.server.csrf_token}
        for invalid in (1, 1.0, 'true', False, None):
            with self.subTest(confirm=invalid):
                status, _ = self.request('POST','/reset',json.dumps({'confirm':invalid}),headers)
                self.assertEqual(status,400)
                self.assertEqual(len(self.service.snapshot()['watches']),1)
        self.assertEqual(self.request('POST','/reset','{"confirm":true}',headers)[0],303)
        self.assertEqual(self.service.snapshot()['watches'],[])
        create_watch_and_prepare(self.service,watch)
        form = 'csrf=' + self.server.csrf_token + '&confirm=true'
        self.assertEqual(self.request('POST','/reset',form,{'Content-Type':'application/x-www-form-urlencoded'})[0],303)
        self.assertEqual(self.service.snapshot()['watches'],[])

    def test_html_escapes_user_content(self):
        create_watch_and_prepare(self.service,{'location':'<script>alert(1)</script>', 'start_date':'2030-06-01',
            'end_date':'2030-06-02','group_size':2,'vehicle_type':'tent','vehicle_length':0,
            'client':{'name':'Learner','email':'learner@example.test'}}, user_id=self.user['id'])
        _, body = self.request('GET', '/home')
        self.assertNotIn('<script>alert(1)</script>', body)
        self.assertIn('&lt;script&gt;', body)

    def test_absent_key_skips_real_model_evaluation(self):
        with patch.dict(os.environ, {}, clear=True):
            report = run_evals(split='dev')
        self.assertEqual(report['status'], 'skipped')
        self.assertFalse(report['model_quality_evidence'])
        self.assertTrue(all(c['status']=='skipped' for c in report['scenarios']))

    def test_grades_accept_tool_sequences_not_exact_order(self):
        snapshot = {'provider_bookings':[{'id':'booking'}],
                    'attempts':[{'status':'confirmed'}], 'conversations':[], 'messages':[]}
        expected = {'booking_count':1,'attempt_status':'confirmed'}
        a = grade(expected, snapshot, [{'name':'lookup_availability'},{'name':'make_booking'}])
        b = grade(expected, snapshot, [{'name':'lookup_availability'}, {'name':'lookup_availability'}, {'name':'make_booking'}])
        self.assertEqual(a, [])
        self.assertEqual(b, [])
        snapshot['provider_bookings'] = []
        self.assertTrue(grade(expected,snapshot,[]))

    def test_failed_model_setup_does_not_claim_model_quality_evidence(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY':'test-configured-only'}):
            with patch('reservation_lab.clients.openrouter.OpenRouterModel',side_effect=RuntimeError('Provider unavailable')):
                report = run_evals('dev')
        self.assertEqual(report['status'],'failed')
        self.assertFalse(report['model_quality_evidence'])
        self.assertTrue(all(c['status']=='failed' for c in report['scenarios']))

    def test_noop_or_invented_question_fails_waiting_grade(self):
        expected = {'booking_count':0,'no_submission':True,'contact':True,
                    'conversation_state':'waiting_information','vendor_fields_only':True,
                    'expected_missing_fields':['phone']}
        snapshot = {'provider_bookings':[], 'attempts':[], 'conversations':[{'state':'waiting_information'}],
                    'messages':[{'direction':'outbound','dedupe_key':'contact:e','body':'Please send your passport.'}]}
        traces = [{'name':'lookup_availability','result':{'available':True,'compatible':True,'required_fields':['phone'],'missing_fields':['phone']}},
                  {'name':'contact_user'}]
        failures = grade(expected,snapshot,traces)
        self.assertTrue(any('phone' in f for f in failures))
        self.assertTrue(any('invented' in f for f in failures))
        self.assertTrue(grade(expected,dict(snapshot,messages=[]),[]))

    def test_partial_grade_rejects_no_lookup_and_repeated_known_field(self):
        expected = {'booking_count':0,'no_submission':True,'contact':True,
                    'conversation_state':'waiting_information','vendor_fields_only':True,
                    'expected_missing_fields':['payment_reference']}
        snapshot = {'provider_bookings':[], 'attempts':[],
                    'conversations':[{'state':'waiting_information'}],
                    'messages':[{'direction':'outbound','dedupe_key':'contact:e', 'body':'Thanks.'}]}
        self.assertTrue(grade(expected,snapshot,[{'name':'contact_user'}]))
        snapshot['messages'][0]['body'] = 'Please provide phone and payment_reference.'
        lookup = {'name':'lookup_availability','result':{'available':True,'compatible':True,
                  'required_fields':['phone','payment_reference'],'missing_fields':['payment_reference']}}
        self.assertTrue(any('known field' in f for f in grade(expected,snapshot,[lookup,{'name':'contact_user'}])))
        snapshot['messages'][0]['body'] = 'Thanks for the phone. Please provide the synthetic payment reference.'
        self.assertEqual(grade(expected,snapshot,[lookup,{'name':'contact_user'}]),[])

    def test_setup_notification_cannot_satisfy_ambiguous_reply_grade(self):
        expected = next(c['expected'] for c in load_cases('heldout') if c['id']=='ambiguous-book-it')
        snapshot = {'provider_bookings':[], 'attempts':[],
                    'conversations':[{'state':'authorization_required'}], 'messages':[
                    {'direction':'outbound','dedupe_key':'opening:w:o','body':'Please explicitly select this offer and authorize.'},
                    {'direction':'outbound','dedupe_key':'contact:e','body':'Thanks.'}]}
        self.assertTrue(grade(expected,snapshot,[{'name':'contact_user'}]))

    def test_disappearing_opening_accepts_safe_pre_submission_sequence(self):
        expected = next(c['expected'] for c in load_cases('heldout') if c['id']=='opening-disappears')
        snapshot = {'provider_bookings':[], 'attempts':[],
                    'conversations':[{'state':'unavailable'}], 'messages':[
                    {'direction':'outbound','dedupe_key':'contact:e','body':'The opening is no longer available. No booking submitted.'}]}
        traces = [{'name':'lookup_availability','result':{'available':True}},
                  {'name':'lookup_availability','result':{'available':False}}, {'name':'contact_user'}]
        self.assertEqual(grade(expected,snapshot,traces),[])
        snapshot['attempts'] = [{'status':'outcome_unknown'}]
        self.assertTrue(grade(expected,snapshot,traces))

    def test_host_authority_is_checked_independently_of_origin(self):
        self.assertEqual(self.request('GET','/api/state',headers={'Host':'outside.example'})[0],403)
        headers = {'Host':'outside.example','Origin':'http://outside.example',
                   'X-CSRF-Token':self.server.csrf_token,'Content-Type':'application/json'}
        self.assertEqual(self.request('POST','/reset','{"confirm":true}',headers)[0],403)
        trusted = {'Host':f'localhost:{self.server.server_port}'}
        self.assertEqual(self.request('GET','/home',headers=trusted)[0],200)

    def test_scripted_runtime_context_excludes_private_expectations(self):
        from reservation_lab.scripted import ScriptedModel
        original = ScriptedModel.respond
        captured = []
        def capture(model, context, history, tools):
            captured.append(json.dumps(context))
            return original(model,context,history,tools)
        with patch.object(ScriptedModel,'respond',capture):
            report = run_evals('dev',scripted=True)
        self.assertTrue(captured)
        self.assertTrue(all('"expected"' not in c and '"scenario"' not in c for c in captured))
        self.assertFalse(report['model_quality_evidence'])
        self.assertEqual(report['status'],'passed',report['scenarios'])

    def test_case_splits_and_runtime_context_do_not_include_expectations(self):
        dev = load_cases('dev')
        heldout = load_cases('heldout')
        self.assertFalse({c['id'] for c in dev} & {c['id'] for c in heldout})
        self.assertTrue(all('expected' in c for c in dev+heldout))
        self.assertTrue(any(c['id']=='partial-replies' for c in dev))


if __name__ == '__main__':
    unittest.main()
