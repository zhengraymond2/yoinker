"""HTTP boundary and evaluation-report tests; these do not measure LLM quality."""
import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from reservation_lab.storage import Store
from reservation_lab.service import Service
from reservation_lab.web import make_server
from reservation_lab.evals import grade, run_evals, load_cases


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = Service(Store(self.tmp.name + '/lab.sqlite'))
        self.server = make_server(self.service, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        result = response.status, response.read().decode()
        conn.close()
        return result

    def test_home_shows_simulation_and_queued_delivery_distinction(self):
        status, body = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('Simulated provider', body)
        self.assertIn('Queued', body)
        self.assertIn('Delivered', body)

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
        self.service.create_watch(watch)
        headers = {'Content-Type':'application/json','X-CSRF-Token':self.server.csrf_token}
        for invalid in (1, 1.0, 'true', False, None):
            with self.subTest(confirm=invalid):
                status, _ = self.request('POST','/reset',json.dumps({'confirm':invalid}),headers)
                self.assertEqual(status,400)
                self.assertEqual(len(self.service.snapshot()['watches']),1)
        self.assertEqual(self.request('POST','/reset','{"confirm":true}',headers)[0],303)
        self.assertEqual(self.service.snapshot()['watches'],[])
        self.service.create_watch(watch)
        form = 'csrf=' + self.server.csrf_token + '&confirm=true'
        self.assertEqual(self.request('POST','/reset',form,{'Content-Type':'application/x-www-form-urlencoded'})[0],303)
        self.assertEqual(self.service.snapshot()['watches'],[])

    def test_html_escapes_user_content(self):
        self.service.create_watch({'location':'<script>alert(1)</script>', 'start_date':'2030-06-01',
            'end_date':'2030-06-02','group_size':2,'vehicle_type':'tent','vehicle_length':0,
            'client':{'name':'Learner','email':'learner@example.test'}})
        _, body = self.request('GET', '/')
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
        a = grade(expected, snapshot, [{'tool':'lookup_availability'},{'tool':'make_booking'}])
        b = grade(expected, snapshot, [{'tool':'lookup_availability'}, {'tool':'lookup_availability'}, {'tool':'make_booking'}])
        self.assertEqual(a, [])
        self.assertEqual(b, [])
        snapshot['provider_bookings'] = []
        self.assertTrue(grade(expected,snapshot,[]))

    def test_failed_model_setup_does_not_claim_model_quality_evidence(self):
        with patch.dict(os.environ, {'OPENAI_API_KEY':'test-configured-only'}):
            with patch('reservation_lab.agent.OpenAIModel',side_effect=RuntimeError('SDK unavailable')):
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
        self.assertEqual(self.request('GET','/',headers=trusted)[0],200)

    def test_scripted_runtime_context_excludes_private_expectations(self):
        from reservation_lab.agent import ScriptedModel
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
