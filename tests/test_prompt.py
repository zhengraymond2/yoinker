"""Prompt navigation contract checks; no real model or email requests occur."""
import hashlib
from importlib.resources import files
import io
import json
import os
from pathlib import Path
import tomllib
import unittest
from unittest.mock import patch

from reservation_lab.agent import TOOL_SCHEMAS
from reservation_lab.domain import CLIENT_FIELDS
from reservation_lab.clients.openrouter import OpenRouterModel
from reservation_lab.prompting import DIRECTIVE, PROMPT_VERSION, STAGE_NAMES, STAGE_RESOURCES, open_stage


class PromptContractTests(unittest.TestCase):
    def resource(self, name):
        return files('reservation_lab').joinpath('prompts', name).read_text(encoding='utf-8')

    def test_entry_is_primary_only_and_reaches_real_adapter(self):
        self.assertEqual(DIRECTIVE, self.resource('primary.md'))
        self.assertNotIn('# Tool: lookup_availability', DIRECTIVE)
        response={'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
            {'id':'open','type':'function','function':{'name':'open_prompt','arguments':'{"name":"email"}'}}]}}]}
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test-only-key'},clear=True), patch('reservation_lab.clients.openrouter.build_opener') as factory:
            factory.return_value.open.return_value=io.BytesIO(json.dumps(response).encode())
            model=OpenRouterModel()
            model.respond({'event':{'kind':'agent_episode','payload':{'trigger':'email_received'}}},[],TOOL_SCHEMAS)
            payload=json.loads(factory.return_value.open.call_args.args[0].data)
        self.assertEqual(payload['messages'][0],{'role':'system','content':DIRECTIVE})
        self.assertEqual(model.configuration['prompt_version'],PROMPT_VERSION)
        self.assertEqual(model.configuration['entry_prompt_sha256'],hashlib.sha256(DIRECTIVE.encode()).hexdigest())
        self.assertEqual(payload['tool_choice'],'required')

    def test_selected_stage_returns_only_its_documents_with_reproducible_hash(self):
        opened=open_stage('outcome')
        self.assertEqual(opened['name'],'outcome')
        self.assertEqual(opened['resources'],list(STAGE_RESOURCES['outcome']))
        self.assertEqual(opened['sha256'],hashlib.sha256(opened['content'].encode()).hexdigest())
        self.assertEqual(opened,open_stage('outcome'))
        self.assertIn('# Tool: contact_user',opened['content'])
        self.assertIn('# Tool: finish',opened['content'])
        self.assertNotIn('# Tool: make_booking',opened['content'])
        self.assertNotIn('# Reservation assistant',opened['content'])
        self.assertIn('# Tool: make_booking',open_stage('reservation')['content'])

    def test_invalid_stage_names_cannot_select_arbitrary_files(self):
        for name in ('../.env','primary.md','tools/contact_user','email.md','EMAIL','',None,3,True,[],{}):
            with self.subTest(name=name), self.assertRaises(ValueError):
                open_stage(name)

    def test_catalog_and_stage_guides_have_navigation_examples(self):
        self.assertEqual(set(STAGE_NAMES),{'watch','email','reservation','outcome','recovery'})
        self.assertGreaterEqual(DIRECTIVE.count('### Example '),3)
        for stage in STAGE_NAMES:
            self.assertIn('`'+stage+'`',DIRECTIVE)
            content=self.resource(stage+'.md')
            self.assertGreaterEqual(content.count('### Example '),3,stage)
        for field in ('event','trigger','events','watch','offer','client','profile','messages','latest_email','booking_attempts','related_conversations','related_messages','communication'):
            self.assertIn('`'+field+'`',DIRECTIVE)

    def test_each_tool_has_available_input_output_contract_and_examples(self):
        guides={name:self.resource('tools/'+name+'.md') for name in (
            'open_prompt','validate_user_details','lookup_availability','make_booking','contact_user','finish')}
        available='\n'.join(open_stage(name)['content'] for name in STAGE_NAMES)
        for name,guide in guides.items():
            self.assertIn('# Tool: '+name,available)
            self.assertGreaterEqual(guide.count('### Example '),3,name)
            self.assertIn('Inputs',guide)
            self.assertIn('Outputs',guide)
        for tool in TOOL_SCHEMAS:
            for argument in tool['parameters']['properties']:
                self.assertIn('`'+argument+'`',guides[tool['name']])
        for field in CLIENT_FIELDS:
            self.assertIn('`'+field+'`',guides['lookup_availability'])
        for outcome in ('confirmed','needs_information','unavailable','payment_failed','failed','outcome_unknown'):
            self.assertIn('`'+outcome+'`',guides['make_booking'])
        for argument in ('authorization','message_id','client_version','quote'):
            self.assertIn('`'+argument+'`',guides['make_booking'])
        for argument in ('outcome','reason'):
            self.assertIn('`'+argument+'`',guides['finish'])
        self.assertIn('`outcome`',guides['contact_user'])

    def test_every_navigable_resource_is_packaged(self):
        root=Path(__file__).resolve().parents[1]
        config=tomllib.loads((root/'pyproject.toml').read_text())
        patterns=config['tool']['setuptools']['package-data']['reservation_lab']
        resources={'primary.md'} | {path for group in STAGE_RESOURCES.values() for path in group}
        for resource in resources:
            self.assertTrue(any(Path('prompts',resource).match(pattern) for pattern in patterns),resource)
            self.assertTrue(files('reservation_lab').joinpath('prompts',resource).is_file())
        self.assertFalse(files('reservation_lab').joinpath('prompts/reservation_agent.md').is_file())

    def test_tool_result_prompts_are_not_automatically_customer_messages(self):
        primary=DIRECTIVE.lower()
        self.assertIn('contact_user',primary)
        self.assertIn('no automatic',primary)
        self.assertIn('no customer email',self.resource('recovery.md').lower())
        self.assertNotIn('application sends the result notice',self.resource('tools/make_booking.md').lower())


if __name__=='__main__':
    unittest.main()
