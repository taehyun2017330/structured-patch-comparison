"""Recorded isolated Codex CLI transport; no generated tool use is accepted."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import tempfile
import time
import uuid

from .isolation import profile, command, safe_env
from .wire import strict_schema, decode_response


MODEL_INSTRUCTIONS = (
    'You are a bounded research assistant. Use only the data supplied in this request. '
    'Do not use tools, external sources, memories, or filesystem context. '
    'Return only the requested JSON. Preserve uncertainty and do not invent evidence.\n'
)
DISABLED_FEATURES = (
    'apps', 'browser_use', 'browser_use_external', 'computer_use', 'image_generation',
    'remote_plugin', 'plugins', 'memories', 'hooks', 'shell_tool', 'shell_snapshot',
    'multi_agent', 'multi_agent_v2', 'view_image', 'workspace_dependencies', 'goals',
    'sleep_tool', 'skill_search',
)


def provider_profile(read_paths, write_paths=(), *, network='provider'):
    """Permit managed preferences without adding user/project filesystem reads.

    CFPreferences requires these OS-owned notification/version shared-memory
    objects even when its exact preference domain is readable. The deny-default
    filesystem policy is unchanged, and preference writes remain prohibited.
    """
    ipc_names = ['apple.shm.notification_center', 'apple.cfprefs.daemonv1',
                 f'apple.cfprefs.{os.getuid()}v1']
    return (profile(read_paths, write_paths, network)
            + '(allow user-preference-read (preference-domain "com.openai.codex"))\n'
            + '(allow ipc-posix-shm-read-data '
            + ' '.join(f'(ipc-posix-name {json.dumps(name)})' for name in ipc_names)
            + ')\n')


def cli_arguments(cli, out):
    """The role sees the packet, fixed instructions, and no enabled context tools."""
    argv = [str(cli), '--no-daemon', 'exec', '--strict-config', '--ignore-user-config', '--ignore-rules',
            '--ephemeral', '--skip-git-repo-check', '--sandbox', 'read-only',
            '--color', 'never', '--json', '--model', 'gpt-6-astra',
            '-c', 'model_reasoning_effort="high"', '-c', 'web_search="disabled"',
            '-c', 'approval_policy="never"',
            '-c', 'model_instructions_file='+json.dumps(str(out/'model-instructions.txt'))]
    for feature in DISABLED_FEATURES:
        argv += ['--disable', feature]
    return argv + ['--cd', str(out), '--output-schema', str(out/'schema.json'),
                   '--output-last-message', str(out/'last-message.json'), '-']


def event_problems(events):
    """CLI diagnostics are neither model text nor evidence of attempted tools."""
    items = [e['item'] for e in events if isinstance(e.get('item'), dict)]
    diagnostics = [i for i in items if i.get('type') == 'error']
    forbidden = [i for i in items if i.get('type') not in ('agent_message', 'reasoning', 'error')]
    return diagnostics, forbidden


def clock_state(start_monotonic, start_wall, now_monotonic, now_wall, timeout):
    """An absolute deadline does not shrink again on each polling iteration.

    Wall time catches suspended-host time on platforms whose monotonic clock
    pauses during sleep. A clock gap is recorded conservatively, not retried.
    """
    monotonic_elapsed = now_monotonic - start_monotonic
    wall_elapsed = now_wall - start_wall
    gap = wall_elapsed - monotonic_elapsed
    return {"monotonic_elapsed_seconds": monotonic_elapsed,
            "wall_elapsed_seconds": wall_elapsed,
            "wall_monotonic_gap_seconds": gap,
            "clock_gap_detected": abs(gap) > 5,
            "deadline_exceeded": max(monotonic_elapsed, wall_elapsed) >= timeout}


def emitted_identifiers(events):
    """Only identifiers actually emitted by the CLI, never inferred request IDs."""
    result = {}
    for event in events:
        for key in ("request_id", "response_id", "thread_id", "turn_id"):
            value = event.get(key)
            if isinstance(value, str) and value and value not in result.setdefault(key, []):
                result[key].append(value)
    return result


class CodexProvider:
    def __init__(self, config, output, budgets, *, boundary_verified=False):
        self.config = config
        self.output = Path(output).resolve(); self.output.mkdir(parents=True,exist_ok=False)
        self.budgets = budgets
        self.calls = self.input_tokens = self.output_tokens = self.cached_tokens = 0
        self.cache_write_tokens = 0
        self.reasoning_tokens = 0
        self.reasoning_known = True
        self.usage_complete = True
        self.boundary_verified = boundary_verified
        if config.get('model') != 'gpt-6-astra' or config.get('reasoning_effort') != 'high':
            raise ValueError('This protocol requires gpt-6-astra/high; no silent substitution')
        self.cli = Path(config['cli']).resolve()
        if not self.cli.is_file():
            raise ValueError('Missing pinned Codex executable')
        self.started = time.monotonic()
        self.started_wall = time.time()

    def accounting(self):
        # Counters retain only usage actually emitted by completed CLI turns.
        # Once a request's usage is missing they are lower bounds, never totals.
        recorded = {'reported_tokens':self.input_tokens+self.output_tokens,
                    'input_tokens':self.input_tokens,'output_tokens':self.output_tokens,
                    'reasoning_tokens':self.reasoning_tokens,
                    'cached_input_tokens':self.cached_tokens,
                    'cache_write_input_tokens':self.cache_write_tokens}
        return {'calls':self.calls,'usage_complete':self.usage_complete,
            'reported_tokens':recorded['reported_tokens'] if self.usage_complete else None,
            'input_tokens':self.input_tokens if self.usage_complete else None,
            'output_tokens':self.output_tokens if self.usage_complete else None,
            'reasoning_tokens':self.reasoning_tokens if self.usage_complete and self.reasoning_known else None,
            'cached_input_tokens':self.cached_tokens if self.usage_complete else None,
            'cache_write_input_tokens':self.cache_write_tokens if self.usage_complete else None,
            'recorded_token_subtotals_lower_bounds':recorded,
            'recorded_subtotals_scope':'Only usage fields received from completed turns; missing usage is excluded, not zero',
            'reasoning_included_in_output_tokens':True,
            'reasoning_included_in_output':True,
            'reported_cost_usd':None,'cost_accounting':'Unavailable from subscription CLI',
            'model':self.config['model'],'model_version':None,
            'model_identity_evidence':'Pinned CLI --model; backend version not exposed',
            'reasoning_effort':self.config['reasoning_effort'],
            'accounting_kind':'provider_reported','isolation_verified':self.boundary_verified}

    def _record_usage(self, usage):
        if not isinstance(usage,dict) or not all(type(usage.get(k)) is int and usage[k]>=0 for k in ['input_tokens','output_tokens']):
            self.usage_complete=False
            return False
        if not all(type(usage.get(k,0)) is int and usage.get(k,0)>=0
                   for k in ['cached_input_tokens','cache_write_input_tokens']):
            self.usage_complete=False
            return False
        self.input_tokens+=usage['input_tokens']; self.output_tokens+=usage['output_tokens']
        self.cached_tokens+=usage.get('cached_input_tokens',0)
        self.cache_write_tokens+=usage.get('cache_write_input_tokens',0)
        reasoning=usage.get('reasoning_output_tokens',usage.get('reasoning_tokens'))
        if type(reasoning) is int and reasoning>=0:
            self.reasoning_tokens+=reasoning
        else:
            self.reasoning_known=False
        return True

    def request(self, phase, payload, schema):
        if not self.boundary_verified:
            raise RuntimeError('Verified OS read boundary required')
        if not self.usage_complete or self.calls >= self.budgets['max_calls']:
            raise RuntimeError('Model request budget/usage gate closed')
        if self.input_tokens+self.output_tokens >= self.budgets['max_total_tokens']:
            raise RuntimeError('Token ceiling reached')
        run_clock=clock_state(self.started,self.started_wall,time.monotonic(),time.time(),
                              self.budgets['run_timeout_seconds'])
        if run_clock['clock_gap_detected']:
            raise RuntimeError('Host sleep or wall-clock discontinuity detected before request')
        if run_clock['deadline_exceeded']:
            raise RuntimeError('Generation time ceiling reached')
        response_schema=strict_schema(schema)
        request_id=str(uuid.uuid4())
        packet={'phase':phase,'model':self.config['model'],'reasoning_effort':'high',
                'client_request_id':request_id,'payload':payload,'response_schema':response_schema,
                'remaining_aggregate_tokens':self.budgets['max_total_tokens']-self.input_tokens-self.output_tokens}
        prompt=('Use only this supplied data. Do not use tools or access any files. '
                'Return one JSON object directly matching response_schema. Do not serialize it inside a string. '
                'Do not provide commentary. Use native JSON values for expected observations; '
                'only null, boolean, number, string, or arrays nested at most four levels are supported. '
                'Candidate agreement and original behavior are not correctness oracles.\n'+json.dumps(packet))
        if len(prompt.encode())>self.budgets['max_context_bytes']:
            raise RuntimeError('Context byte ceiling exceeded before call')
        self.calls += 1
        out=self.output/f'{self.calls:03d}-{phase}'; out.mkdir()
        (out/'request.json').write_text(json.dumps(packet,indent=2)+'\n')
        (out/'prompt.txt').write_text(prompt)
        (out/'model-instructions.txt').write_text(MODEL_INSTRUCTIONS)
        (out/'schema.json').write_text(json.dumps(response_schema,indent=2)+'\n')
        codex_home=Path(self.config['codex_home']).resolve()
        temporary_home=Path(tempfile.mkdtemp(prefix='comparison-model-home-'))
        isolated_home=temporary_home/'codex';isolated_home.mkdir()
        # Only authentication/catalog files are readable. Project, candidate,
        # evaluator, session, memory, and user instruction files are not mounted.
        auth_files=[codex_home/'auth.json',codex_home/'models_cache.json']
        for path in auth_files:
            if path.exists(): (isolated_home/path.name).symlink_to(path)
        app_bundle=next((p for p in self.cli.parents if p.name.endswith('.app')),self.cli.parent)
        readable=[out,temporary_home,app_bundle,*[p for p in auth_files if p.exists()]]
        writable=[out,temporary_home]
        (out/'policy.sb').write_text(provider_profile(readable,writable))
        argv=cli_arguments(self.cli,out)
        argv=command(out/'policy.sb',argv)
        env=safe_env(temporary_home,{'CODEX_HOME':str(isolated_home)})
        remaining_seconds=self.budgets['run_timeout_seconds']-max(
            run_clock['monotonic_elapsed_seconds'],run_clock['wall_elapsed_seconds'])
        request_timeout=min(600,remaining_seconds)
        metadata={'phase':phase,'request_id':request_id,'request_id_scope':'client-generated correlation ID',
            'provider_request_id':None,'call':self.calls,
            'started_at':datetime.now(timezone.utc).isoformat(),'argv':argv,
            'model':'gpt-6-astra','reasoning_effort':'high','status':'error',
            'provider_model_version':None,'unavailable_fields':['provider_model_version','cost_usd','hidden_system_messages'],
            'isolation':'OS deny-default reads, explicit auth/catalog/runtime/packet allowlist; tool events rejected',
            'managed_preferences':'Exact Codex preference domain and OS notification shared-memory reads; no writes',
            'model_instructions_sha256':hashlib.sha256(MODEL_INSTRUCTIONS.encode()).hexdigest(),
            'disabled_context_features':list(DISABLED_FEATURES),
            'cli_sha256':hashlib.sha256(self.cli.read_bytes()).hexdigest(),
            'response_wire':'direct phase-schema JSON object; strict local validation; no response repair',
            'response_schema_sha256':hashlib.sha256(json.dumps(response_schema,sort_keys=True).encode()).hexdigest(),
            'request_timeout_seconds':request_timeout,
            'timeout_policy':'Fixed absolute wall and monotonic deadlines; clock gaps over 5 seconds stop without retry',
            'budget_enforcement':'Pre-call request/context/time checks; provider-reported token overruns invalidate run; not a pre-call dollar guarantee'}
        started=time.monotonic(); started_wall=time.time(); process=None
        try:
            with (out/'prompt.txt').open('rb') as inp,(out/'events.jsonl').open('xb') as stdout,(out/'stderr.log').open('xb') as stderr:
                process=subprocess.Popen(argv,cwd=out,env=env,stdin=inp,stdout=stdout,stderr=stderr,start_new_session=True)
                while process.poll() is None:
                    clock=clock_state(started,started_wall,time.monotonic(),time.time(),request_timeout)
                    if clock['clock_gap_detected']:
                        metadata['clock_failure']=clock
                        raise RuntimeError('Host sleep or wall-clock discontinuity detected during request')
                    if clock['deadline_exceeded']:
                        metadata['clock_failure']=clock
                        raise RuntimeError('Model process timeout')
                    if sum((out/n).stat().st_size for n in ['events.jsonl','stderr.log'])>4*1024*1024:
                        raise RuntimeError('Model log limit exceeded')
                    time.sleep(.05)
            clock=clock_state(started,started_wall,time.monotonic(),time.time(),request_timeout)
            if clock['clock_gap_detected'] or clock['deadline_exceeded']:
                metadata['clock_failure']=clock
                raise RuntimeError('Model process completed after clock discontinuity or deadline')
            events=[json.loads(line) for line in (out/'events.jsonl').read_text().splitlines() if line.strip()]
            metadata['emitted_identifiers']=emitted_identifiers(events)
            ids=metadata['emitted_identifiers'].get('request_id',[])
            if len(ids)==1: metadata['provider_request_id']=ids[0]
            completed=[e for e in events if e.get('type')=='turn.completed']
            if len(completed)==1:
                usage=completed[0].get('usage',{})
                if self._record_usage(usage):
                    metadata['usage']=usage
            else: self.usage_complete=False
            if process.returncode or not self.usage_complete:
                raise RuntimeError('Codex CLI call failed or usage unavailable; inspect recorded stderr/events')
            if self.input_tokens+self.output_tokens>self.budgets['max_total_tokens']:
                raise RuntimeError('Reported aggregate token ceiling exceeded')
            diagnostics,forbidden=event_problems(events)
            if diagnostics:
                raise RuntimeError('Codex CLI reported configuration/runtime diagnostics; inspect recorded events')
            if forbidden:
                raise RuntimeError('Model attempted forbidden tool use; run invalid')
            response=decode_response((out/'last-message.json').read_text(),response_schema)
            (out/'response.json').write_text(json.dumps(response,indent=2)+'\n')
            metadata['status']='complete'
            return response
        except BaseException as error:
            metadata['error']=str(error)
            if 'usage' not in metadata: self.usage_complete=False
            raise
        finally:
            if process:
                try:
                    try: os.killpg(process.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    process.wait(timeout=5)
                except OSError as error:
                    metadata['cleanup_error']=str(error)
                    self.usage_complete=False
            if 'usage' not in metadata and (out/'events.jsonl').exists():
                # A failed process can still have emitted a complete usage event.
                # Retain malformed/partial lines verbatim; only complete records
                # can recover accounting, and they never make the call successful.
                recovered_events=[]; malformed_lines=[]
                for line_number,line in enumerate((out/'events.jsonl').read_text(errors='replace').splitlines(),1):
                    if not line.strip(): continue
                    try: event=json.loads(line)
                    except ValueError:
                        malformed_lines.append(line_number); continue
                    if isinstance(event,dict): recovered_events.append(event)
                completed=[e for e in recovered_events if e.get('type')=='turn.completed']
                if len(completed)==1:
                    usage=completed[0].get('usage',{})
                    if self._record_usage(usage):
                        self.usage_complete=True
                        metadata['usage']=usage
                        metadata['usage_recovery']='Exact completed turn event already present in preserved CLI log after failed call'
                metadata['emitted_identifiers']=emitted_identifiers(recovered_events)
                ids=metadata['emitted_identifiers'].get('request_id',[])
                if len(ids)==1: metadata['provider_request_id']=ids[0]
                if malformed_lines: metadata['malformed_event_line_numbers']=malformed_lines
            metadata['elapsed_seconds']=time.monotonic()-started
            metadata['wall_elapsed_seconds']=time.time()-started_wall
            metadata['ended_at']=datetime.now(timezone.utc).isoformat()
            metadata['accounting']=self.accounting()
            (out/'metadata.json').write_text(json.dumps(metadata,indent=2)+'\n')
            shutil.rmtree(temporary_home)
