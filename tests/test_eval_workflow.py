"""Observable agent-workflow grading tests; no real model requests occur."""
import json
import os
import unittest
from unittest.mock import patch

from reservation_lab.evals import grade, run_evals


class EvalWorkflowTests(unittest.TestCase):
    def test_customer_message_requires_model_contact_evidence(self):
        message={'direction':'outbound','body':'A hand-written runtime notice.',
                 'dedupe_key':'episode-stop:episode-1'}
        failures=grade({'agent_authored_messages':True},{'messages':[message]},[])
        self.assertTrue(any('model contact_user' in failure for failure in failures))
        message.update(body='The agent composed this answer.',dedupe_key='contact:episode-1')
        trace={'name':'contact_user','episode_id':'episode-1',
               'arguments':{'message':message['body'],'outcome':'waiting_for_user'},
               'result':{'status':'queued'}}
        self.assertEqual(grade({'agent_authored_messages':True},{'messages':[message]},[trace]),[])

    def test_navigation_requires_observable_successful_prompt_open(self):
        self.assertTrue(grade({'prompt_navigation':True},{},[]))
        opened={'name':'open_prompt','result':{'name':'email','content':'Instructions',
                'sha256':'known-hash','resources':['email.md']}}
        self.assertEqual(grade({'prompt_navigation':True},{},[opened]),[])
        opened['result']={'status':'failed','reason_code':'invalid_arguments'}
        self.assertTrue(grade({'prompt_navigation':True},{},[opened]))

    def test_booking_result_requires_later_model_composed_contact(self):
        booking={'name':'make_booking','episode_id':'episode-1','sequence':1,
                 'result':{'status':'confirmed','booking_id':'known-booking'}}
        contact={'name':'contact_user','episode_id':'episode-1','sequence':2,'result':{'status':'queued'}}
        history=[{'type':'model','calls':[{'id':'book','name':'make_booking'}]},
                 {'type':'tool','call_id':'book','name':'make_booking','result':booking['result']},
                 {'type':'model','calls':[{'id':'contact','name':'contact_user'}]},
                 {'type':'tool','call_id':'contact','name':'contact_user','result':contact['result']}]
        snapshot={'episodes':[{'id':'episode-1','history':history}]}
        self.assertTrue(grade({'booking_followup':True},{},[contact,booking]))
        self.assertEqual(grade({'booking_followup':True},snapshot,[booking,contact]),[])
        contact['episode_id']='unrelated-episode'
        self.assertTrue(grade({'booking_followup':True},snapshot,[booking,contact]))

    def test_batched_booking_and_contact_cannot_claim_observed_outcome(self):
        booking={'name':'make_booking','episode_id':'episode-1','sequence':1,
                 'result':{'status':'confirmed','booking_id':'known-booking'}}
        contact={'name':'contact_user','episode_id':'episode-1','sequence':2,'result':{'status':'queued'}}
        history=[{'type':'model','calls':[{'id':'book','name':'make_booking'},
                                         {'id':'contact','name':'contact_user'}]},
                 {'type':'tool','call_id':'book','name':'make_booking','result':booking['result']},
                 {'type':'tool','call_id':'contact','name':'contact_user','result':contact['result']}]
        snapshot={'episodes':[{'id':'episode-1','history':history}]}
        self.assertTrue(grade({'booking_followup':True},snapshot,[booking,contact]))
        self.assertTrue(grade({'booking_followup':True},{},[booking,contact]))

    def test_scripted_report_includes_agent_generated_opening_and_prompt_manifest(self):
        report=run_evals('dev',scripted=True)
        self.assertFalse(report['model_quality_evidence'])
        self.assertIn('entry_prompt_sha256',report)
        self.assertNotIn('directive_sha256',report)
        self.assertEqual(report['status'],'passed',report['scenarios'])
        for case in report['scenarios']:
            self.assertEqual(case['phases'][0]['kind'],'opening')
            self.assertTrue(case['phases'][0]['opened_prompts'])
            self.assertTrue(case['phases'][0]['episode_ids'])
            opening_ids=set(case['phases'][0]['episode_ids'])
            self.assertTrue(any(t['name']=='contact_user' and t['episode_id'] in opening_ids
                                for t in case['tool_calls']))

    def test_real_mode_calls_selected_model_for_first_notification(self):
        captured=[]
        class Probe:
            configuration={'kind':'software_boundary_probe','model':'probe'}
            def respond(self,context,history,tools):
                captured.append(context)
                raise RuntimeError('Intentional software probe; no model request')
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'configured-test-only'},clear=True), \
                patch('reservation_lab.clients.openrouter.OpenRouterModel',return_value=Probe()):
            report=run_evals('dev')
        self.assertTrue(captured)
        self.assertTrue(all(context['trigger']=='opening_detected' for context in captured))
        for context in captured:
            raw=json.dumps(context)
            for private in ('"expected"','"scenario"','"scripted_decision"'):
                self.assertNotIn(private,raw)
        self.assertEqual(report['status'],'failed')
        self.assertFalse(report['model_quality_evidence'])


if __name__=='__main__':
    unittest.main()
