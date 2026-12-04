"""Command-line entry point; run ``python -m reservation_lab --help``."""
import argparse
from datetime import date, timedelta
import json
import os
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(description='Local reservation agent lab: simulated provider with real email.')
    parser.add_argument('--db',default='lab.sqlite',help='SQLite path (default: lab.sqlite); use the same path for web and worker')
    commands = parser.add_subparsers(dest='command',required=True)
    init = commands.add_parser('init',help='Initialize SQLite, optionally add a demo watch and matching opening')
    init.add_argument('--demo',action='store_true')
    web = commands.add_parser('web',help='Serve the local UI')
    web.add_argument('--port',type=int,default=8000)
    worker = commands.add_parser('worker',help='Poll watches, deliver queued mail and process reply events')
    worker.add_argument('--scripted',action='store_true',help='Offline software demonstration; not an LLM quality evaluation')
    worker.add_argument('--simulated-email',action='store_true',help='Explicit offline email transport; sends no real mail')
    worker.add_argument('--tool-budget',type=int,default=8)
    worker.add_argument('--poll-interval',type=float,default=2)
    commands.add_parser('mail-check',help='Verify configured SMTP and IMAP login without sending mail')
    commands.add_parser('reset',help='Clear all application and provider state in this database; stop worker first')
    evaluate = commands.add_parser('eval',help='Run fresh-environment model evals or explicitly scripted software checks')
    evaluate.add_argument('--split',choices=['dev','heldout'],default='dev')
    evaluate.add_argument('--output',default='eval-results/report.json')
    evaluate.add_argument('--model')
    evaluate.add_argument('--tool-budget',type=int,default=8)
    evaluate.add_argument('--scripted',action='store_true')
    args = parser.parse_args(argv)
    try:
        from .mail import MailSettings, SMTPIMAPTransport, SimulatedMailTransport, load_dotenv
        load_dotenv()
        if args.command == 'mail-check':
            settings=MailSettings.from_env()
            if not settings.configured:
                print(settings.status['reason'])
                return 2
            SMTPIMAPTransport(settings).check_connection()
            print('SMTP and IMAP authentication succeeded; no email was sent.')
            return 0
        if args.command == 'eval':
            from .evals import run_evals
            report = run_evals(args.split,args.scripted,args.model,args.tool_budget,args.output)
            print(f"{report['mode']}: {report['status']} — {args.output}")
            for case in report['scenarios']:
                print(f"  {case['id']}: {case['status']} ({len(case['tool_calls'])} tool calls)")
                for failure in case['failures']:
                    print(f'    {failure}')
            if report.get('reason'):
                print(report['reason'])
            return 1 if report['status']=='failed' else 0
        from .storage import Store
        from .service import Service
        store = Store(args.db)
        transport=SimulatedMailTransport() if getattr(args,'simulated_email',False) else SMTPIMAPTransport(MailSettings.from_env())
        service = Service(store, mail_transport=transport)
        if args.command in {'web','worker'}: service.prepare_real_email()
        if args.command == 'init':
            if args.demo:
                if store.list('watches') or service.provider.inventory():
                    raise ValueError('--demo requires an empty environment; use reset first')
                start = date.today() + timedelta(days=7)
                end = start + timedelta(days=2)
                dates = {'location':'Pine Lake','start_date':start.isoformat(),'end_date':end.isoformat()}
                service.create_watch(dict(dates,group_size=2,vehicle_type='rv',vehicle_length=20,
                    preferences='Quiet site if available',client={'name':'Sam Learner','email':'rwen6228@gmail.com','payment_reference':'test_ok'}))
                service.provider.expose(dict(dates,max_group_size=4,vehicle_types=['tent','car','rv'],
                    max_vehicle_length=25,required_fields=['name','email','payment_reference'],
                    scenario='success',expires_at=store.clock()+86400))
            print(f'Initialized {args.db}' + (' with a demo watch and opening.' if args.demo else '.'))
        elif args.command == 'reset':
            service.reset()
            print(f'Reset {args.db}; all simulated state cleared.')
        elif args.command == 'web':
            from .web import make_server
            server = make_server(service,port=args.port)
            print(f'Reservation Lab: http://127.0.0.1:{server.server_port}/home',flush=True)
            try:
                server.serve_forever()
            finally:
                server.server_close()
        elif args.command == 'worker':
            from .agent import OpenAIModel, ScriptedModel
            from .worker import Worker
            if not 1 <= args.tool_budget <= 100:
                raise ValueError('--tool-budget must be from 1 through 100')
            if not 0.05 <= args.poll_interval <= 60:
                raise ValueError('--poll-interval must be from 0.05 through 60 seconds')
            model = ScriptedModel() if args.scripted else OpenAIModel() if os.environ.get('OPENAI_API_KEY') else None
            print('Worker: ' + ('SCRIPTED SOFTWARE DEMO (no model quality evidence)' if args.scripted else
                  'real OpenAI tool-calling model' if model else 'model unconfigured; replies wait until configured and resumed'),flush=True)
            print('Email: '+service.mail_status['mode']+' — '+service.mail_status['reason'],flush=True)
            Worker(service,model=model,tool_budget=args.tool_budget).run(poll_interval=args.poll_interval)
        return 0
    except KeyboardInterrupt:
        return 0
    except (ValueError,RuntimeError,ImportError) as exc:
        print(f'Error: {exc}',file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
