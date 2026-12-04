"""Prompt-contract wiring tests; no real model or email requests occur."""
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
from reservation_lab.prompting import DIRECTIVE, PROMPT_VERSION
from reservation_lab.domain import CLIENT_FIELDS
from reservation_lab.prompting import compose_prompt, prompt_paths
from reservation_lab.clients.openrouter import OpenRouterModel


class PromptContractTests(unittest.TestCase):
    def prompt(self):
        return compose_prompt()

    def test_canonical_prompt_reaches_real_adapter_system_message(self):
        prompt=self.prompt()
        response={'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
            {'id':'ask','type':'function','function':{'name':'contact_user','arguments':'{"message":"Please confirm your reservation."}'}}]}}],
            'usage':{'prompt_tokens':10,'completion_tokens':5}}
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test-only-key'},clear=True), patch('reservation_lab.clients.openrouter.build_opener') as factory:
            factory.return_value.open.return_value=io.BytesIO(json.dumps(response).encode())
            model=OpenRouterModel()
            model.respond({'latest_email':{'body':'Could you check the dates?'}},[],TOOL_SCHEMAS)
            payload=json.loads(factory.return_value.open.call_args.args[0].data)
        self.assertEqual(payload['messages'][0],{'role':'system','content':prompt})
        self.assertEqual(DIRECTIVE,prompt)
        self.assertEqual(model.configuration['prompt_version'],PROMPT_VERSION)
        self.assertEqual(model.configuration['directive_sha256'],hashlib.sha256(prompt.encode()).hexdigest())
        self.assertEqual(payload['tool_choice'],'required')
        self.assertEqual({t['function']['name'] for t in payload['tools']},{t['name'] for t in TOOL_SCHEMAS})
        self.assertNotIn('test-only-key',prompt)

    def test_prompt_documents_every_tool_argument_and_client_field(self):
        prompt=self.prompt()
        for tool in TOOL_SCHEMAS:
            heading=f'# Tool: {tool["name"]}'
            self.assertIn(heading,prompt)
            section=prompt.split(heading,1)[1].split('\n# ',1)[0]
            self.assertGreaterEqual(section.count('### Example '),3)
            self.assertIn('Inputs',section)
            self.assertIn('Outputs',section)
            for argument in tool['parameters']['properties']:
                self.assertIn('`'+argument+'`',section)
        booking=files('reservation_lab').joinpath('prompts/tools/make_booking.md').read_text(encoding='utf-8')
        for field in ('authorization','message_id','client_version','quote'):
            self.assertIn('`'+field+'`',booking)
        for field in CLIENT_FIELDS:
            self.assertIn('`'+field+'`',prompt)
        for status in ('confirmed','needs_information','unavailable','payment_failed','failed','outcome_unknown'):
            self.assertIn('`'+status+'`',prompt)
        for result_field in ('available','compatible','required_fields','missing_fields','constraints','client_version','conversation_id','reason_code','booking_id'):
            self.assertIn('`'+result_field+'`',prompt)

    def test_prompt_resource_is_in_distribution_configuration(self):
        root=Path(__file__).resolve().parents[1]
        config=tomllib.loads((root/'pyproject.toml').read_text())
        patterns=config['tool']['setuptools']['package-data']['reservation_lab']
        for resource in prompt_paths():
            self.assertTrue(any(Path('prompts',resource).match(pattern) for pattern in patterns), resource)
            self.assertTrue(files('reservation_lab').joinpath('prompts',resource).is_file())
        self.assertFalse(files('reservation_lab').joinpath('prompts/reservation_agent.md').is_file())
        self.assertTrue(self.prompt().startswith('# Reservation assistant'))

    def test_components_can_be_selected_without_unrelated_guides(self):
        prompt=compose_prompt(task=None,tools=('contact_user',))
        self.assertEqual(prompt_paths(task=None,tools=('contact_user',)),('primary.md','tools/contact_user.md'))
        self.assertIn('# Tool: contact_user',prompt)
        self.assertNotIn('# Email response workflow',prompt)
        self.assertNotIn('# Tool: make_booking',prompt)
        self.assertEqual(prompt.count('# Reservation assistant'),1)

    def test_invalid_component_selections_are_rejected(self):
        for task in ('../secrets','email.md','unknown',3):
            with self.subTest(task=task), self.assertRaises(ValueError):
                compose_prompt(task=task)
        for tools in (('contact_user','contact_user'),('unknown',),'contact_user',None,('contact_user',3)):
            with self.subTest(tools=tools), self.assertRaises(ValueError):
                compose_prompt(tools=tools)

    def test_email_context_and_examples_are_documented(self):
        email=files('reservation_lab').joinpath('prompts/email.md').read_text(encoding='utf-8')
        self.assertGreaterEqual(email.count('### Example '),3)
        for field in ('latest_email','messages','watch','offer','client','client_version'):
            self.assertIn('`'+field+'`',email)


if __name__=='__main__':
    unittest.main()
