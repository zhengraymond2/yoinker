"""Software boundary tests for real OpenRouter requests; no model calls occur."""
import importlib
import hashlib
import copy
import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from reservation_lab.agent import TOOL_SCHEMAS
from reservation_lab.evals import run_evals


class OpenRouterTests(unittest.TestCase):
    def adapter(self):
        try:
            return importlib.import_module('reservation_lab.clients.openrouter')
        except ImportError:
            self.fail('OpenRouter adapter is not implemented')

    def response(self, message=None, **extra):
        payload={'id':'chat-test','model':'openai/gpt-4.1-mini',
                 'choices':[{'message':message or {'role':'assistant','content':'Waiting.'}}],
                 'usage':{'prompt_tokens':12,'completion_tokens':4,'total_tokens':16}}
        payload.update(extra)
        return io.BytesIO(json.dumps(payload).encode())

    def test_missing_router_key_requires_explicit_scripted_mode(self):
        module=self.adapter()
        with patch.dict(os.environ,{},clear=True):
            self.assertIsNone(module.configured_model())
            with self.assertRaisesRegex(ValueError,'OPENROUTER_API_KEY'):
                module.OpenRouterModel()
            self.assertEqual(module.configured_model(scripted=True).configuration['kind'],'scripted_offline')

    def test_request_uses_router_model_config_and_canonical_local_tools(self):
        module=self.adapter()
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test-router-key','OPENROUTER_MODEL':'anthropic/claude-sonnet-4'},clear=True), patch.object(module,'build_opener') as factory:
            opener=factory.return_value
            opener.open.return_value=self.response()
            model=module.configured_model()
            result=model.respond({'client':{'name':'Ada'}},[],TOOL_SCHEMAS)
            request=opener.open.call_args.args[0]
            payload=json.loads(request.data)
            self.assertEqual(request.full_url,'https://openrouter.ai/api/v1/chat/completions')
            self.assertEqual(request.get_header('Authorization'),'Bearer test-router-key')
            self.assertEqual(payload['model'],'anthropic/claude-sonnet-4')
            self.assertEqual({t['function']['name'] for t in payload['tools']},{t['name'] for t in TOOL_SCHEMAS})
            self.assertEqual(len(payload['tools']),len(TOOL_SCHEMAS))
            self.assertEqual(payload.get('tool_choice'),'required')
            self.assertNotIn('parallel_tool_calls',payload)
            self.assertEqual(opener.open.call_args.kwargs['timeout'],45)
            self.assertEqual(result['usage']['total_tokens'],16)
            self.assertEqual(model.configuration['provider'],'openrouter')
            self.assertEqual(model.configuration.get('tool_choice'),'required')
            self.assertEqual(model.configuration['entry_prompt_sha256'],hashlib.sha256(module.DIRECTIVE.encode()).hexdigest())
            self.assertNotIn('directive_sha256',model.configuration)
            self.assertNotIn('test-router-key',repr(model.configuration))

    def test_default_model_request_keeps_supported_routing_parameters(self):
        module=self.adapter()
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            factory.return_value.open.return_value=self.response()
            model=module.OpenRouterModel()
            model.respond({},[],TOOL_SCHEMAS)
            payload=json.loads(factory.return_value.open.call_args.args[0].data)
            self.assertEqual(payload['model'],'openai/gpt-4.1-mini')
            # Neither advertised default-model endpoint lists this optional
            # parameter; requiring support would filter out every provider.
            self.assertNotIn('parallel_tool_calls',payload)
            self.assertEqual(payload['provider'],{'require_parameters':True})
            self.assertEqual(len(payload['tools']),len(TOOL_SCHEMAS))
            self.assertEqual(payload.get('tool_choice'),'required')
            self.assertEqual(model.configuration['application_tool_execution'],'serial')
            self.assertNotIn('parallel_tool_calls',model.configuration)

    def test_initial_request_can_expose_only_prompt_navigation(self):
        module=self.adapter()
        navigation=next(tool for tool in TOOL_SCHEMAS if tool['name']=='open_prompt')
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            factory.return_value.open.return_value=self.response()
            module.OpenRouterModel().respond({},[],[navigation])
            payload=json.loads(factory.return_value.open.call_args.args[0].data)
        self.assertEqual([tool['function']['name'] for tool in payload['tools']],['open_prompt'])
        self.assertEqual(payload['tool_choice'],'required')

    def test_tool_subset_rejects_empty_unknown_duplicate_and_altered_schemas(self):
        module=self.adapter()
        navigation=next(tool for tool in TOOL_SCHEMAS if tool['name']=='open_prompt')
        changed=copy.deepcopy(navigation)
        changed['parameters']={'type':'object','properties':{'unsafe_path':{'type':'string'}}}
        invalid=[[],[navigation,navigation],[dict(navigation,name='read_arbitrary_file')],
                 [changed],[None],'open_prompt']
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            model=module.OpenRouterModel()
            for tools in invalid:
                with self.subTest(tools=tools),self.assertRaises(ValueError):
                    model.respond({},[],tools)
            self.assertFalse(factory.return_value.open.called)

    def test_narrowed_tool_subset_keeps_previous_booking_call_and_result(self):
        module=self.adapter()
        navigation=next(tool for tool in TOOL_SCHEMAS if tool['name']=='open_prompt')
        assistant={'role':'assistant','content':None,'tool_calls':[
            {'id':'prior-book','type':'function','function':{'name':'make_booking','arguments':'{}'}}]}
        history=[{'type':'model','output':[assistant]},
                 {'type':'tool','call_id':'prior-book','name':'make_booking',
                  'result':{'status':'confirmed','booking_id':'known-booking'}}]
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            factory.return_value.open.return_value=self.response()
            module.OpenRouterModel().respond({},history,[navigation])
            payload=json.loads(factory.return_value.open.call_args.args[0].data)
        self.assertEqual([tool['function']['name'] for tool in payload['tools']],['open_prompt'])
        self.assertEqual(payload['messages'][2],assistant)
        self.assertEqual(payload['messages'][3]['tool_call_id'],'prior-book')
        self.assertEqual(json.loads(payload['messages'][3]['content']),{'status':'confirmed','booking_id':'known-booking'})

    def test_tool_calls_and_reasoning_are_replayed_with_matching_results(self):
        module=self.adapter()
        reasoning=[{'type':'reasoning.encrypted','data':'opaque','id':'reason-1','format':'test'}]
        assistant={'role':'assistant','content':None,'reasoning_details':reasoning,
            'tool_calls':[{'id':'call-1','type':'function','function':{'name':'lookup_availability','arguments':'{"offer_id":"offer-1","client":{}}'}}]}
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            opener=factory.return_value
            opener.open.side_effect=[self.response(assistant),self.response()]
            model=module.OpenRouterModel()
            first=model.respond({'authorized':True},[],TOOL_SCHEMAS)
            self.assertEqual(first['calls'][0]['arguments']['offer_id'],'offer-1')
            history=[{'type':'model','output':first['output']},
                     {'type':'tool','call_id':'call-1','name':'lookup_availability','result':{'available':True}}]
            model.respond({'authorized':True},history,TOOL_SCHEMAS)
            requests=[json.loads(call.args[0].data) for call in opener.open.call_args_list]
            self.assertTrue(all(request.get('tool_choice')=='required' for request in requests))
            self.assertTrue(all(len(request['tools'])==len(TOOL_SCHEMAS) for request in requests))
            messages=requests[-1]['messages']
            self.assertEqual(messages[2]['reasoning_details'],reasoning)
            self.assertEqual(messages[2]['tool_calls'],assistant['tool_calls'])
            self.assertEqual(messages[3]['role'],'tool')
            self.assertEqual(messages[3]['tool_call_id'],'call-1')
            self.assertEqual(json.loads(messages[3]['content']),{'available':True})

    def test_opened_prompt_is_replayed_as_tool_result_without_changing_entry(self):
        module=self.adapter()
        assistant={'role':'assistant','content':None,'tool_calls':[
            {'id':'open-stage','type':'function','function':{'name':'open_prompt','arguments':'{"name":"email"}'}}]}
        opened={'name':'email','content':'Checked-in email workflow and relevant tools.',
                'sha256':'fixture-hash','resources':['email.md','tools/contact_user.md']}
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            factory.return_value.open.side_effect=[self.response(assistant),self.response()]
            model=module.OpenRouterModel()
            first=model.respond({'event':{'trigger':'email_reply'}},[],TOOL_SCHEMAS)
            history=[{'type':'model','output':first['output']},
                     {'type':'tool','call_id':'open-stage','name':'open_prompt','result':opened}]
            model.respond({'event':{'trigger':'email_reply'}},history,TOOL_SCHEMAS)
            messages=json.loads(factory.return_value.open.call_args.args[0].data)['messages']
        self.assertEqual(messages[0],{'role':'system','content':module.DIRECTIVE})
        self.assertNotIn(opened['content'],messages[0]['content'])
        self.assertEqual(messages[-1]['tool_call_id'],'open-stage')
        self.assertEqual(json.loads(messages[-1]['content']),opened)

    def test_bad_tool_json_is_returned_for_application_validation(self):
        module=self.adapter()
        message={'role':'assistant','content':None,'tool_calls':[{'id':'bad','type':'function',
                 'function':{'name':'make_booking','arguments':'{not-json'}}]}
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
            factory.return_value.open.return_value=self.response(message)
            result=module.OpenRouterModel().respond({},[],TOOL_SCHEMAS)
        self.assertIsNone(result['calls'][0]['arguments'])

    def test_nonfinite_tool_arguments_are_safe_invalid_calls(self):
        module=self.adapter()
        for literal in ('NaN','Infinity','-Infinity','1e999'):
            arguments='{"client":{"nested":[{"value":'+literal+'}]}}'
            message={'role':'assistant','content':None,'tool_calls':[{'id':'nonfinite','type':'function',
                     'function':{'name':'lookup_availability','arguments':arguments}}]}
            with self.subTest(literal=literal),patch.dict(os.environ,{'OPENROUTER_API_KEY':'secret-token'},clear=True),patch.object(module,'build_opener') as factory:
                factory.return_value.open.return_value=self.response(message)
                result=module.OpenRouterModel().respond({},[],TOOL_SCHEMAS)
                self.assertIsNone(result['calls'][0]['arguments'])
                json.dumps(result,allow_nan=False)
                self.assertEqual(factory.return_value.open.call_count,1)

    def test_overflow_in_usage_or_reasoning_is_a_static_response_error(self):
        module=self.adapter()
        messages=[{'role':'assistant','content':'secret-token'},
                  {'role':'assistant','content':'secret-token',
                   'reasoning_details':[{'type':'reasoning.summary','score':'OVERFLOW'}]}]
        payloads=[{'choices':[{'message':messages[0]}],'usage':{'total_tokens':'OVERFLOW'}},
                  {'choices':[{'message':messages[1]}]},
                  {'choices':[{'message':messages[0]}],'extra':{'deep':[{'number':'OVERFLOW'}]}}]
        for payload in payloads:
            raw=json.dumps(payload).replace('"OVERFLOW"','1e999').encode()
            with self.subTest(payload=payload),patch.dict(os.environ,{'OPENROUTER_API_KEY':'secret-token'},clear=True),patch.object(module,'build_opener') as factory:
                factory.return_value.open.return_value=io.BytesIO(raw)
                with self.assertRaisesRegex(RuntimeError,'invalid model response') as caught:
                    module.OpenRouterModel().respond({},[],TOOL_SCHEMAS)
                self.assertNotIn('secret-token',str(caught.exception))
                self.assertEqual(factory.return_value.open.call_count,1)

    def test_nonfinite_call_consumes_budget_without_repeating_model_request(self):
        from reservation_lab.agent import Agent
        from reservation_lab.clients.mail import SimulatedMailTransport
        from reservation_lab.scripted import ScriptedModel
        from reservation_lab.service import Service
        from reservation_lab.db.storage import Store
        from reservation_lab.runtime.worker import Worker
        module=self.adapter()
        with tempfile.TemporaryDirectory() as directory:
            store=Store(directory+'/episode.sqlite')
            service=Service(store,mail_transport=SimulatedMailTransport())
            dates={'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'}
            service.create_watch(dict(dates,group_size=2,client={'name':'Ada','email':'ada@example.test','payment_reference':'test_ok'}))
            offer=service.provider.expose(dates)
            service.poll()
            bootstrap=Worker(service,model=ScriptedModel())
            for _ in range(20):
                if not bootstrap.tick(): break
            conversation=store.list('conversations')[0]
            trace_offset=len(store.list('traces'))
            message_count=len(store.list('messages'))
            event=service.reply(conversation['id'],'Please book.')
            message={'role':'assistant','content':None,'tool_calls':[{'id':'bad','type':'function',
                'function':{'name':'lookup_availability','arguments':'{"client":{"group_size":1e999}}'}}]}
            with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
                factory.return_value.open.return_value=self.response(message)
                agent=Agent(store,service.provider,module.OpenRouterModel(),tool_budget=1)
                episode=agent.run(conversation['id'],event['id'])
                self.assertEqual(episode['state'],'budget_exhausted')
                self.assertEqual(episode['tool_calls'],1)
                self.assertEqual(store.list('traces')[trace_offset]['result']['reason_code'],'invalid_arguments')
                self.assertEqual(store.list('attempts'),[])
                self.assertEqual(len(store.list('messages')),message_count+1)
                self.assertEqual(agent.run(conversation['id'],event['id'])['state'],'budget_exhausted')
                self.assertEqual(factory.return_value.open.call_count,1)

    def test_http_and_network_errors_never_expose_token_or_provider_body(self):
        module=self.adapter()
        errors=[HTTPError('https://openrouter.ai/api/v1/chat/completions',401,'secret-token',{},io.BytesIO(b'secret-token and private response')),
                URLError('secret-token internal message')]
        for error in errors:
            with self.subTest(error=type(error).__name__),patch.dict(os.environ,{'OPENROUTER_API_KEY':'secret-token'},clear=True),patch.object(module,'build_opener') as factory:
                factory.return_value.open.side_effect=error
                with self.assertRaises(RuntimeError) as caught:
                    module.OpenRouterModel().respond({},[],TOOL_SCHEMAS)
                self.assertNotIn('secret-token',str(caught.exception))
                self.assertEqual(factory.return_value.open.call_count,1)

    def test_invalid_and_oversized_response_fail_safely(self):
        module=self.adapter()
        for raw in [b'not-json',b'{}',json.dumps({'choices':[]}).encode(),
                    b'{"choices":[{"message":{"role":"assistant","content":"ok"}}],"usage":{"total_tokens":NaN}}',
                    b'x'*(2*1024*1024+1)]:
            with self.subTest(size=len(raw)),patch.dict(os.environ,{'OPENROUTER_API_KEY':'test'},clear=True),patch.object(module,'build_opener') as factory:
                factory.return_value.open.return_value=io.BytesIO(raw)
                with self.assertRaises(RuntimeError): module.OpenRouterModel().respond({},[],TOOL_SCHEMAS)

    def test_explicit_model_overrides_environment_and_invalid_config_rejected(self):
        module=self.adapter()
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test','OPENROUTER_MODEL':'openai/gpt-4.1-mini'},clear=True):
            self.assertEqual(module.OpenRouterModel('google/gemini-2.5-flash').model,'google/gemini-2.5-flash')
            with self.assertRaises(ValueError): module.OpenRouterModel('invalid\nmodel')
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'bad\r\nkey'},clear=True):
            with self.assertRaises(ValueError): module.OpenRouterModel()

    def test_real_evals_use_router_configuration_and_skip_without_router_key(self):
        self.adapter()
        with patch.dict(os.environ,{'OPENROUTER_MODEL':'custom/model'},clear=True):
            report=run_evals('dev')
        self.assertEqual(report['status'],'skipped')
        self.assertEqual(report['provider'],'openrouter')
        self.assertEqual(report['model'],'custom/model')
        self.assertIn('OPENROUTER_API_KEY',report['reason'])
        self.assertFalse(report['model_quality_evidence'])

    def test_router_eval_constructor_failure_does_not_fabricate_quality(self):
        module=self.adapter()
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'configured-test-key'},clear=True),patch.object(module,'OpenRouterModel',side_effect=RuntimeError('Model setup unavailable')):
            report=run_evals('dev',model_name='custom/selected')
        self.assertEqual(report['status'],'failed')
        self.assertFalse(report['model_quality_evidence'])
        self.assertEqual(report['model'],'custom/selected')


if __name__=='__main__': unittest.main()
