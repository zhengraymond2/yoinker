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
