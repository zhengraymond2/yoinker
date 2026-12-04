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

from reservation_lab.agent import DIRECTIVE, PROMPT_VERSION, TOOL_SCHEMAS
from reservation_lab.domain import CLIENT_FIELDS
from reservation_lab.openrouter import OpenRouterModel


class PromptContractTests(unittest.TestCase):
    def prompt(self):
        resource=files('reservation_lab').joinpath('prompts/reservation_agent.md')
        self.assertTrue(resource.is_file(), 'The canonical agent prompt must be a packaged, checked-in resource')
        return resource.read_text(encoding='utf-8')

    def test_canonical_prompt_reaches_real_adapter_system_message(self):
        prompt=self.prompt()
        response={'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
            {'id':'ask','type':'function','function':{'name':'contact_user','arguments':'{"message":"Please confirm your reservation."}'}}]}}],
            'usage':{'prompt_tokens':10,'completion_tokens':5}}
        with patch.dict(os.environ,{'OPENROUTER_API_KEY':'test-only-key'},clear=True), patch('reservation_lab.openrouter.build_opener') as factory:
            factory.return_value.open.return_value=io.BytesIO(json.dumps(response).encode())
            model=OpenRouterModel()
            model.respond({'authorized':False},[],TOOL_SCHEMAS)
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
        for index,tool in enumerate(TOOL_SCHEMAS,1):
            heading=f'## {index}. {tool["name"]}'
            self.assertIn(heading,prompt)
            section=prompt.split(heading,1)[1].split('\n## ',1)[0]
            self.assertIn('Inputs',section)
            self.assertIn('Outputs',section)
            for argument in tool['parameters']['properties']:
                self.assertIn('`'+argument+'`',section)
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
        self.assertTrue(any(Path('prompts/reservation_agent.md').match(pattern) for pattern in patterns))
        self.assertTrue(self.prompt().startswith('# Reservation agent'))


if __name__=='__main__':
    unittest.main()
