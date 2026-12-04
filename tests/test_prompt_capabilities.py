"""Read-before-use capability checks; no real model or email requests."""
import copy
from pathlib import Path
import tempfile
import unittest

from reservation_lab.agent import Agent, TOOL_SCHEMAS
from reservation_lab.service import Service
from reservation_lab.db.storage import Store
from reservation_lab.prompting import open_stage


class PromptCapabilityTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory();self.addCleanup(directory.cleanup)
        self.store=Store(Path(directory.name)/'lab.sqlite',clock=lambda:2000000000)
        self.service=Service(self.store)
        dates={'location':'Cove','start_date':'2035-07-01','end_date':'2035-07-03'}
        self.watch=self.service.create_watch(dict(dates,group_size=2,client={'email':'ada@example.test'}))
        self.offer=self.service.provider.expose(dates)
        self.service.poll();self.conversation=self.store.list('conversations')[0]
        self.event=self.store.events()[0]

    def test_only_open_prompt_is_initially_exposed_then_guides_unlock_their_tools(self):
        observed=[]
        class Navigate:
            def respond(model,context,history,tools):
                observed.append({t['name'] for t in tools})
                name='watch' if len(observed)==1 else 'reservation'
                if len(observed)<3:return {'calls':[{'id':str(len(observed)),'name':'open_prompt','arguments':{'name':name}}]}
                return {'calls':[{'id':'finish','name':'finish','arguments':{'outcome':'waiting_for_user','reason':'No message needed.'}}]}
        before=copy.deepcopy(TOOL_SCHEMAS)
        result=Agent(self.store,self.service.provider,Navigate()).run(self.conversation['id'],self.event['id'])
        self.assertEqual(result['state'],'waiting_for_user')
        self.assertEqual(observed[0],{'open_prompt'})
        self.assertEqual(observed[1],{'open_prompt','validate_user_details','contact_user','finish'})
        self.assertEqual(observed[2],{t['name'] for t in TOOL_SCHEMAS})
        self.assertEqual(TOOL_SCHEMAS,before)

    def test_a_tool_not_exposed_in_the_response_cannot_piggyback_on_open_prompt(self):
        class Batch:
            def respond(self,*args):return {'calls':[
                {'id':'guide','name':'open_prompt','arguments':{'name':'watch'}},
                {'id':'send','name':'contact_user','arguments':{'message':'Not yet read.','outcome':'waiting_for_user'}}]}
        result=Agent(self.store,self.service.provider,Batch(),2).run(self.conversation['id'],self.event['id'])
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('messages'),[])
        self.assertEqual(self.store.list('traces')[-1]['result']['reason_code'],'invalid_arguments')

    def test_unread_and_unknown_tools_are_rejected_without_side_effects(self):
        for name in ('make_booking','unrecognized_tool'):
            with self.subTest(name=name):
                event=self.store.event('agent_episode',{'conversation_id':self.conversation['id']},'unread:'+name)
                class Skip:
                    def respond(self,*args):return {'calls':[{'id':'skip','name':name,'arguments':{}}]}
                result=Agent(self.store,self.service.provider,Skip(),1).run(self.conversation['id'],event['id'])
                self.assertEqual(result['state'],'budget_exhausted')
                trace=next(t for t in self.store.list('traces') if t['episode_id']==result['id'])
                self.assertEqual(trace['result']['reason_code'],'invalid_arguments')
                self.assertEqual(self.store.list('messages'),[])
                self.assertEqual(self.store.list('attempts'),[])

    def test_opened_manifest_restores_capabilities_on_restart_but_prior_episode_does_not(self):
        guide=open_stage('watch'); observed=[]
        self.store.put('episodes',{'id':'running','conversation_id':self.conversation['id'],'event_id':self.event['id'],
            'state':'running','tool_calls':1,'budget':8,'usage':[],
            'opened_prompts':[{k:guide[k] for k in ('name','sha256','resources')}],
            'history':[{'type':'tool','call_id':'opened','name':'open_prompt','result':guide}]})
        class Finish:
            def respond(model,context,history,tools):
                observed.append({t['name'] for t in tools})
                return {'calls':[{'id':'done','name':'finish','arguments':{'outcome':'waiting_for_user','reason':'Recovered the read guide.'}}]}
        agent=Agent(Store(self.store.path),self.service.provider,Finish())
        self.assertEqual(agent.run(self.conversation['id'],self.event['id'])['state'],'waiting_for_user')
        self.assertEqual(observed,[{'open_prompt','validate_user_details','contact_user','finish'}])
        self.assertEqual({t['name'] for t in agent.available_tools({'prior_episodes':[guide]})},{'open_prompt'})


if __name__=='__main__':unittest.main()
