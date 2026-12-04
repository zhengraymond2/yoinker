"""Explicit offline fixture setup; these helpers are not model-quality evidence."""
from reservation_lab.agent import Agent
from reservation_lab.scripted import ScriptedModel


def prepare_initial_events(service):
    store=service.store
    for event in store.events():
        if event['kind']!='agent_episode' or event['payload'].get('trigger') not in {'watch_created','opening_detected'}:continue
        if any(e['event_id']==event['id'] for e in store.list('episodes')):continue
        Agent(store,service.provider,ScriptedModel()).run(event['payload']['conversation_id'],event['id'])
        store.finish(event['job_id'])


def poll_and_notify(service):
    count=service.poll()
    prepare_initial_events(service)
    return count


def create_watch_and_prepare(service, data, **kwargs):
    watch=service.create_watch(data,**kwargs)
    prepare_initial_events(service)
    return watch


def reply_traces(store):
    event_ids={e['id'] for e in store.events() if e['payload'].get('trigger') not in {'watch_created','opening_detected'}}
    episode_ids={e['id'] for e in store.list('episodes') if e['event_id'] in event_ids}
    return [t for t in store.list('traces') if t['episode_id'] in episode_ids and t['name']!='open_prompt']


def with_guidance(model):
    """Explicit software-fixture navigator; never bypasses runtime capability checks.

    Focused guard tests can propose a business action; this fixture first reads
    the relevant documented bundle and then lets the model fixture propose it
    again. Navigation/capability tests deliberately do not use this helper.
    """
    class Guided:
        configuration=getattr(model,'configuration',{'kind':'scripted_test_fixture'})
        def respond(self,context,history,tools):
            response=model.respond(context,history,tools)
            names={tool['name'] for tool in tools}
            for call in response.get('calls',[]):
                name=call.get('name')
                if name in {'lookup_availability','make_booking','contact_user','finish','validate_user_details'} and name not in names:
                    stage='reservation' if name in {'lookup_availability','make_booking'} else 'email' if name=='validate_user_details' else 'outcome'
                    return {'calls':[{'id':'fixture-guide-'+str(len(history)),'name':'open_prompt','arguments':{'name':stage}}]}
            return response
    return Guided()
