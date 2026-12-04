"""Explicit offline software fixture, never an LLM or evidence of model quality.

The fixed words and decisions in this module make plumbing checks reproducible.
The production agent does not import or silently select this driver.
"""
from datetime import date
from .prompting import PROMPT_VERSION
from .service import new_id


class ScriptedModel:
    """Run supplied fixture decisions without interpreting natural-language email."""
    configuration={'kind':'scripted_offline','model':'scripted','prompt_version':PROMPT_VERSION}

    def __init__(self, *, authorize=False, client_updates=None):
        self.authorize=authorize
        self.client_updates=client_updates or {}

    def respond(self, context, history, tools):
        results=[entry for entry in history if entry.get('type')=='tool']
        business=[entry for entry in results if entry['name']!='open_prompt']
        last=business[-1] if business else None
        trigger=context.get('trigger')
        call=None
        if not results:
            call=('open_prompt',{'name':'watch' if trigger=='watch_created' else 'email'})
        elif last and last['name']=='make_booking' and results[-1]['name']!='open_prompt':
            call=('open_prompt',{'name':'outcome'})
        elif context.get('offer') and context.get('user_id') and not any(e['name']=='validate_user_details' for e in business):
            call=('validate_user_details',{'user_id':context['user_id']})
        else:
            readiness=next((e['result'] for e in reversed(business) if e['name']=='validate_user_details' or e['result'].get('profile_path')),None)
            attempt=next((a for a in context['booking_attempts'] if a['status'] in {'confirmed','submitted','outcome_unknown'}),None)
            if last and last['name']=='make_booking':
                result=last['result']; status=result.get('status','failed')
                if result.get('profile_path'):
                    status='waiting_information'; message=self._profile_message(result)
                elif result.get('reason_code')=='existing_attempt' and result.get('offer_id')!=context['offer']['id']:
                    status='closed_other_offer'; message='A different reservation for these dates is already confirmed.' if result['status']=='confirmed' else 'A different reservation request has an uncertain outcome; a reservation may exist.'
                elif status=='confirmed': message='Your reservation is confirmed.'
                elif status=='outcome_unknown': message='The reservation outcome is uncertain. A reservation may exist, so I will not submit again.'
                elif status=='payment_failed': message='The payment was declined, so the reservation was not booked.'
                elif status=='unavailable': message='This opening is no longer available. No booking was made.'
                elif status=='needs_information':
                    status='waiting_information'; message='Please provide your '+', '.join(result.get('missing_fields',[]))+'.'
                else: status='failed'; message='The reservation request failed. No booking was made.'
                call=('contact_user',{'message':message,'outcome':status})
            elif attempt and trigger not in {'watch_created','opening_detected'}:
                other=attempt['offer_id']!=context['offer']['id']
                state='closed_other_offer' if other else 'confirmed' if attempt['status']=='confirmed' else 'outcome_unknown'
                message=('A different reservation for these dates is already confirmed.' if other and attempt['status']=='confirmed' else
                         'A different reservation request has an uncertain outcome; a reservation may exist.' if other else
                         'Your reservation is already confirmed.' if state=='confirmed' else
                         'The reservation outcome is uncertain. A reservation may exist; I will not submit again.')
                if readiness and not readiness['valid']:message+=' For future reservations: '+self._profile_message(readiness)
                call=('contact_user',{'message':message,'outcome':state})
            elif readiness and not readiness['valid']:
                if not context['communication']['recipient']:
                    call=('finish',{'outcome':'waiting_information','reason':'No saved account email is available.'})
                else:
                    message=self._profile_message(readiness)
                    call=('contact_user',{'message':message,'outcome':'waiting_information'})
            elif trigger=='watch_created':
                if context['communication']['recipient']:
                    call=('contact_user',{'message':self._watch_message(context['watch']),'outcome':'waiting_for_opening'})
                else:
                    call=('finish',{'outcome':'waiting_for_opening','reason':'No saved recipient email is available.'})
            elif not context.get('offer'):
                call=('finish',{'outcome':'waiting_for_opening','reason':'The watch is active; wait for an opening before checking customer details.'})
            elif trigger=='opening_detected':
                watch=context['watch']
                def human(value):
                    day=date.fromisoformat(value);return f"{day.strftime('%B')} {day.day}, {day.year}"
                call=('contact_user',{'message':watch['location']+'\n'+human(watch['start_date'])+' – '+human(watch['end_date']),'outcome':'waiting_for_user'})
            elif last is None or last['name']=='validate_user_details':
                call=('lookup_availability',{'offer_id':context['offer']['id'],'client':dict(context['client'],**self.client_updates)})
            elif last['name']=='lookup_availability':
                result=last['result']
                if not result.get('available'):
                    call=('contact_user',{'message':'This opening is unavailable. No booking was submitted.','outcome':'unavailable'})
                elif not result.get('compatible'):
                    call=('contact_user',{'message':'The current group or vehicle is incompatible with this opening. No booking was submitted.','outcome':'incompatible'})
                elif result.get('missing_fields'):
                    call=('contact_user',{'message':'Please provide your '+', '.join(f.replace('_',' ') for f in result['missing_fields'])+'.','outcome':'waiting_information'})
                elif not self.authorize:
                    call=('contact_user',{'message':'Please confirm whether you would like me to book this reservation with your current details.','outcome':'waiting_for_user'})
                else:
                    call=('make_booking',{'offer_id':context['offer']['id'],'authorization':{'message_id':context['latest_email']['id'],'client_version':context['client_version'],'quote':context['latest_email']['body']}})
            else:
                call=('finish',{'outcome':'stopped','reason':'Fixture has no further planned action.'})
        exposed={tool['name'] for tool in tools}
        if call[0] not in exposed:
            call=('open_prompt',{'name':'reservation' if call[0] in {'lookup_availability','make_booking'} else 'outcome'})
        return {'calls':[{'id':new_id(),'name':call[0],'arguments':call[1]}],'text':'','usage':None}

    @staticmethod
    def _watch_message(watch):
        message=(f"Your watch for {watch['location']} from {watch['start_date']} to {watch['end_date']} "
                 f"is active for {watch['group_size']} guests.")
        if watch.get('vehicle_type'):message+=f" Vehicle: {watch['vehicle_type']}."
        if watch.get('vehicle_length') is not None:message+=f" Vehicle length: {watch['vehicle_length']}."
        if watch.get('preferences'):message+=f" Preferences: {watch['preferences']}."
        return message+" I'll email you when a matching opening is found so you can decide whether to reserve it. No reservation has been made."

    @staticmethod
    def _profile_message(result):
        return 'Please complete your '+', '.join(f.replace('_',' ') for f in result['missing_fields'])+' in your profile at /profile. Add payment methods securely there; do not email card details.'
