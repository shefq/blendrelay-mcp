"""MCP stdio gateway for general Blender work with strict tool contracts."""
import argparse
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

from blendrelay_runtime.errors import DomainError
from blendrelay_runtime.protocol import Client, data_dir
from .job_results import MIN_AGENT_WAIT_SECONDS, wait_and_compact
from .validation import SchemaError, validate

from blendrelay_blender.version import VERSION

LATEST_PROTOCOL='2026-07-28'
LEGACY_PROTOCOLS=('2024-11-05','2025-03-26','2025-06-18','2025-11-25')
SERVER_INFO={'name':'blendrelay-mcp','version':VERSION}
INSTRUCTIONS=('Use BlendRelay tools to inspect and edit the current Blender scene. For full builds, '
    'build_scene_batch and execute_blender_python are primary creation tools; use mesh_edit for '
    'selected topology and capture_viewport for visual refinement. Preserve unrelated content, '
    'use stable operation IDs, and never poll terminal work.')

def obj(properties=None,required=(),additional=False):
    return {'$schema':'https://json-schema.org/draft/2020-12/schema','type':'object',
            'properties':properties or {},'required':list(required),'additionalProperties':additional}

STR={'type':'string'};SHORT={'type':'string','maxLength':200};ID={'type':'string','minLength':1,'maxLength':100}
NUM={'type':'number'};BOOL={'type':'boolean'}
VEC3={'type':'array','items':NUM,'minItems':3,'maxItems':3}
RGBA={'type':'array','items':NUM,'minItems':3,'maxItems':4}
CONTROL={'operation_id':ID,'instance_id':ID,'wait_seconds':{'type':'number','minimum':0,'maximum':30,'description':'Longest time to wait for the job; returns as soon as it finishes. A job still running is waited on for at least 20 s, so prefer one call over repeated short checks.'},'repeat_result':BOOL}
JOB_OUTPUT=obj({'operation_id':ID,'instance_id':ID,'action':STR,
    'status':{'enum':['queued','running','complete','failed','interrupted','cancelled']},
    'error':{},'result':{},'unchanged':BOOL,'next_step':STR},('operation_id','status'))
# MCP requires a tool's outputSchema and structuredContent to be JSON objects, so the
# session list is returned as {"sessions": [...]} (strict clients reject an array).
SESSION_ITEM=obj({'instance_id':ID,'scene_name':STR,'filepath':STR,
    'selection':{'type':'array','items':STR},'version':STR,'workspace_id':{},'asset_policy':{},'asset_scene':{},
    'allow_python_execution':BOOL,'agent_run_id':{},'mcp_call_limit':{'type':'integer'},
    'edit_attempt_limit':{'type':'integer'},'job_poll_limit':{'type':'integer'},
    'max_mcp_calls':{'type':'integer'},'max_edit_attempts':{'type':'integer'},'auto_extend':BOOL,
    'mcp_calls':{'type':'integer'},'edit_attempts':{'type':'integer'},'job_polls':{'type':'integer'},
    'poll_counts':{'type':'object'}},('instance_id',))
SESSION_OUTPUT=obj({'sessions':{'type':'array','items':SESSION_ITEM}},('sessions',))
ASSET_JOB_OUTPUT=obj({'job_id':ID,'status':{'enum':['running','complete','failed','queued','interrupted','cancelled']},
    'created_at':NUM,'instance_id':ID,'result':{},'error':{}},('job_id','status'))
POLICY_OUTPUT=obj({'poly_haven':BOOL,'poly_pizza':BOOL,'pizza_cc0':BOOL,'pizza_cc_by':BOOL,
    'max_download_mb':{'type':'integer'},'local_cache':BOOL,'instance_id':ID},
    ('poly_haven','poly_pizza','pizza_cc0','pizza_cc_by','max_download_mb','local_cache','instance_id'))
CAPABILITIES_OUTPUT=obj({'product':STR,'version':STR,'protocol_version':{'type':'integer'},'mcp_protocol':STR,
    'schema_version':STR,'general_blender':{'type':'object'},
    'workflows':{'type':'array','items':STR},'inspection_sections':{'type':'array','items':STR},
    'image_workflow':STR},('product','version','mcp_protocol','general_blender'))
SOURCE_OUTPUT=obj({'source_id':ID,'path':STR,'next_step':STR},('source_id','path','next_step'))
ARTIFACT_OUTPUT=obj({'mime_type':STR,'offset':{'type':'integer'},'eof':BOOL,
    'total_bytes':{'type':'integer'},'next_offset':{'type':'integer'},'note':STR},('mime_type','offset','eof','total_bytes'))
ANY_OBJECT={'$schema':'https://json-schema.org/draft/2020-12/schema','type':'object','additionalProperties':False}

TOOLS={}
def tool(name,title,method,description,properties=None,required=(),*,action=None,read=False,
         destructive=False,output=ANY_OBJECT,task=False):
    record={'name':name,'title':title,'description':description,'inputSchema':obj(properties,required),
            'outputSchema':output,'annotations':{'readOnlyHint':read,'destructiveHint':destructive,
            'idempotentHint':read,'openWorldHint':False},
            'execution':{'taskSupport':'optional' if task else 'forbidden'},'_method':method}
    if action is not None:record['_action']=action
    TOOLS[name]=record

tool('blendrelay_blender_sessions','Connected Blender Sessions','blender.sessions','List live Blender connections.',read=True,output=SESSION_OUTPUT)
tool('inspect_blender_data','Inspect Blender Data','blender.submit','Inspect bounded Blender datablock summaries for non-mesh workflows.',
     {**CONTROL,'data_type':{'enum':['objects','collections','materials','node_groups','actions','armatures','images','worlds','cameras','lights','scenes']},
      'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':200}},('data_type',),action='inspect_data',read=True,output=JOB_OUTPUT,task=True)
tool('inspect_scene','Inspect Blender Scene','blender.submit','Read compact scene or named-object information without changing Blender.',
     {**CONTROL,'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':200},
      'object_name':SHORT,'names':{'type':'array','items':SHORT,'maxItems':50}},action='inspect',read=True,output=JOB_OUTPUT,task=True)
tool('get_scene_info','Get Scene Summary','blender.submit','Read a compact summary of the active scene and selection.',CONTROL,action='get_scene_info',read=True,output=JOB_OUTPUT,task=True)
tool('get_object_info','Get Blender Object','blender.submit','Read transforms, bounds, mesh counts, materials and modifiers for one named object.',
     {**CONTROL,'name':SHORT},('name',),action='get_object_info',read=True,output=JOB_OUTPUT,task=True)
tool('mesh_edit','Edit Selected Mesh','blender.submit','Run one validated operation on selected mesh elements in Blender Edit Mode.',
     {**CONTROL,'operation':{'enum':['bevel','extrude','inset','bridge','move_normal','assign_material']},
      'distance':{'type':'number','minimum':-10000,'maximum':10000},'segments':{'type':'integer','minimum':1,'maximum':64},'material':SHORT},
     ('operation',),action='mesh_edit',destructive=True,output=JOB_OUTPUT,task=True)
tool('validate_mesh_selection','Validate Selected Mesh','blender.submit','Check selected or named meshes for common geometry defects.',
     {**CONTROL,'names':{'type':'array','items':SHORT,'maxItems':50}},action='validate_selection',read=True,output=JOB_OUTPUT,task=True)
tool('capture_viewport','Capture Blender Viewport','blender.submit',
     'Capture an image for visual verification: the 3D viewport as shown; with view="camera" a quick render through the scene '
     'camera (the look of the final picture, with lights, sky and mist); with view="around" six views around the subject in one '
     'image (front, front right, back right, back, left, above), lit by a light of its own. `only` shows the named objects alone. '
     'The result includes the mean brightness.',
     {**CONTROL,'max_dimension':{'type':'integer','minimum':128,'maximum':2048},'view':{'enum':['viewport','camera','around']},
      'only':{'type':'array','items':SHORT,'maxItems':50}},
     action='screenshot',read=True,output=JOB_OUTPUT,task=True)
tool('capture_focused_view','Capture Focused View','blender.submit',
     'Capture one or more dependable framed camera views of target objects with evaluated bounds, occlusion diagnostics, and optional matrix replay.',
     {**CONTROL,
      'target_objects':{'type':'array','items':SHORT,'minItems':1,'maxItems':50},
      'camera_position_hints':{'type':'array','items':VEC3,'maxItems':4},
      'context_mode':{'enum':['full_scene','targets_and_nearby','targets_only']},
      'padding':{'type':'number','minimum':0,'maximum':3,
                 'description':'Margin around the targets as a fraction of the frame, e.g. 0.15 for 15%. '
                               'A scale factor above 1 is also accepted (1.25 means a 25% margin). Effective margin is 2-45%.'},
      'max_dimension':{'type':'integer','minimum':128,'maximum':2048,'description':'Render max dimension (capped at 512 for cycles)'},
      'render_mode':{'enum':['auto','workbench','eevee','cycles']},
      'camera_matrix_world':{'type':'array','items':NUM,'minItems':16,'maxItems':16},
      'lens_mm':{'type':'number','minimum':5,'maximum':500},
      'cycles_samples':{'type':'integer','minimum':1,'maximum':512}},
     ('target_objects',),action='capture_focused_view',read=True,output=JOB_OUTPUT,task=True)
tool('execute_blender_python','Execute Blender Python','blender.submit','Execute arbitrary Python inside Blender. The namespace includes bpy, mathutils, and br helpers for collection, material, assign, cube, cylinder, area_light, camera, look_at, world, and smooth, and br recipes for natural shapes: blob, skin_body and fuse make one continuous surface for a creature or character, paint colours a region of it with a clean edge and tint with a soft one, sculpt swells, hollows, pushes, smooths or pinches part of it like a brush, quads rebuilds it light and even, unwrap gives it UVs, rig gives it a weighted skeleton, surface_at finds where to seat small parts on it, natural_material gives fur, skin, bark, leaf, moss and rock surfaces, eyes, mouth, line_on and spikes add the details of a face and body, tree, forest, bush, grass, scatter, rock, terrain and height_at make plants and ground, daylight sets sun, sky and mist, and check measures floating parts and the weight of the scene. Requires scene authorization.',
     {**CONTROL,'code':{'type':'string','minLength':1,'maxLength':524288},'label':{'type':'string','maxLength':120},'save_checkpoint':BOOL,
      'look':{'enum':['viewport','camera','around'],'description':'Return a picture with the result, in the same step: the viewport, a quick render through the scene camera, or six views around the subject in one image. Use it in place of a separate capture call.'},'look_only':{'type':'array','items':SHORT,'maxItems':50,'description':'Objects to show alone in that picture.'},},
     ('code',),action='execute',destructive=True,output=JOB_OUTPUT,task=True)
tool('build_scene_batch','Build Scene Batch','blender.submit','Create common objects, materials, lights, cameras and world settings in one strict batch. Use Python for custom geometry.',
     {**CONTROL,'label':SHORT,'operations':{'type':'array','minItems':1,'maxItems':500,'items':obj({
       'type':{'enum':['collection','material','cube','cylinder','sphere','cone','plane','torus','empty','text','area_light','point_light','sun_light','camera','world','assign_material','transform','parent','duplicate','delete','modifier','keyframe']},
       'name':SHORT,'collection':SHORT,'location':VEC3,'dimensions':VEC3,'target':VEC3,'rotation':VEC3,'scale':VEC3,
       'source':SHORT,'parent':SHORT,'text':{'type':'string','maxLength':10000},'modifier_type':SHORT,'frame':{'type':'integer','minimum':-1048574,'maximum':1048574},'data_path':SHORT,
       'color':RGBA,'material':SHORT,'object':SHORT,'metallic':{'type':'number','minimum':0,'maximum':1},
       'roughness':{'type':'number','minimum':0,'maximum':1},'bevel':{'type':'number','minimum':0,'maximum':1000},
       'radius':{'type':'number','minimum':0.000001,'maximum':100000},'depth':{'type':'number','minimum':0.000001,'maximum':100000},
       'vertices':{'type':'integer','minimum':3,'maximum':512},'energy':{'type':'number','minimum':0,'maximum':1000000000},
       'size':{'type':'number','minimum':0.000001,'maximum':100000},'lens':{'type':'number','minimum':1,'maximum':500},
       'strength':{'type':'number','minimum':0,'maximum':100000}},('type',))}},('operations',),
     action='build_batch',destructive=True,output=JOB_OUTPUT,task=True)
tool('list_scene_versions','List Scene Versions','blender.submit','List BlendRelay full-scene checkpoints.',CONTROL,action='versions',read=True,output=JOB_OUTPUT,task=True)
tool('create_scene_checkpoint','Create Scene Checkpoint','blender.submit','Save an explicit full-scene checkpoint.',
     {**CONTROL,'label':{'type':'string','minLength':1,'maxLength':120}},('label',),action='checkpoint',output=JOB_OUTPUT,task=True)
tool('restore_scene_version','Restore Scene Version','blender.submit','Replace the current scene with a selected checkpoint.',
     {**CONTROL,'version_id':ID},('version_id',),action='restore',destructive=True,output=JOB_OUTPUT,task=True)
tool('blendrelay_blender_job','Read Blender Job','blender.job','Read a queued or running Blender job. Do not poll terminal jobs.',
     {'operation_id':ID,'instance_id':ID,'wait_seconds':CONTROL['wait_seconds'],'repeat_result':BOOL},('operation_id',),read=True,output=JOB_OUTPUT)

tool('get_asset_policy','Get Asset Policy','assets.policy','Read active provider, licence and download policy.',{'instance_id':ID},read=True,output=POLICY_OUTPUT)
tool('search_assets','Search Permitted Assets','assets.search','Search enabled asset sources according to active scene policy.',
     {'query':{'type':'string','minLength':1,'maxLength':200},'provider':{'enum':['local','poly_haven','poly_pizza']},
      'style':{'type':'string','maxLength':100},'max_results':{'type':'integer','minimum':1,'maximum':50},'instance_id':ID},('query',),read=True,output=ASSET_JOB_OUTPUT,task=True)
tool('import_asset','Import Asset','assets.import','Download, verify and import a permitted asset into a dedicated collection.',
     {'asset_id':ID,'collection_name':{'type':'string','maxLength':100},'location':VEC3,
      'scale':{'type':'number','minimum':0.000001,'maximum':10000},'instance_id':ID},('asset_id',),destructive=True,output=ASSET_JOB_OUTPUT,task=True)
tool('list_cached_assets','List Cached Assets','assets.cached','List permitted assets already stored locally.',
     {'query':{'type':'string','maxLength':200},'instance_id':ID},read=True,output=ASSET_JOB_OUTPUT,task=True)
tool('refresh_asset_cache','Refresh Asset Cache','assets.refresh','Rescan cached asset metadata.',{'instance_id':ID},read=True,output=ASSET_JOB_OUTPUT,task=True)
tool('asset_job','Read Asset Job','assets.job','Read an asynchronous asset job; respect its poll interval.',{'job_id':ID},('job_id',),read=True,output=ASSET_JOB_OUTPUT)
tool('blendrelay_get_capabilities','BlendRelay Capabilities','capabilities','Read runtime features and compatibility information.',read=True,output=CAPABILITIES_OUTPUT)
tool('blendrelay_register_source','Register Reference Image','source.register','Copy a supported raster image from an explicitly allowed source root into the artifact store.',
     {'path':{'type':'string','minLength':1,'maxLength':32768}},('path',),destructive=True,output=SOURCE_OUTPUT)
tool('blendrelay_read_artifact','Read BlendRelay Artifact','artifact.read','Read a generated preview, a registered image, or a result too large to return (text, in pages from offset).',
     {'path':{'type':'string','minLength':1,'maxLength':32768},'offset':{'type':'integer','minimum':0}},('path',),read=True,output=ARTIFACT_OUTPUT)


PUBLIC_TOOLS=tuple(TOOLS);ASYNC_ASSET={'search_assets','import_asset','list_cached_assets','refresh_asset_cache'}
BUDGET_TOOLS=set(PUBLIC_TOOLS)-{'blendrelay_get_capabilities','blendrelay_register_source','blendrelay_read_artifact'}
# MAX_TASK_POLLS is a safety net only; with poll_interval() a full 1 h task needs ~790 polls,
# below the runtime's 1200 status reads per job.
TASKS={};TASK_LOCK=threading.RLock();MAX_TASKS=8;MAX_TASK_TTL=3600000;MAX_TASK_POLLS=1000

WMI_START=r"""
$si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0}
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
  CommandLine=$env:BLENDRELAY_RUNTIME_COMMAND; CurrentDirectory=$env:BLENDRELAY_RUNTIME_CWD; ProcessStartupInformation=$si }
exit [int]$r.ReturnValue
"""

def _start_outside_job(command,root):
    """Start the runtime through WMI so it is not a child of the agent's job object."""
    line=subprocess.list2cmdline(command)+' >> '+subprocess.list2cmdline([str(root/'runtime.log')])+' 2>&1'
    env=dict(os.environ,BLENDRELAY_RUNTIME_COMMAND='cmd.exe /d /s /c "'+line+'"',BLENDRELAY_RUNTIME_CWD=str(Path.cwd()))
    try:
        done=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command',WMI_START],
                            env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                            timeout=20,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return done.returncode==0
    except (OSError,subprocess.SubprocessError):
        return False

def ensure_runtime(root):
    client=Client(root,timeout=1)
    try:client.call('capabilities');return
    except (DomainError,OSError):pass
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    command=[sys.executable,'-m','blendrelay_runtime.cli','--data-dir',str(root),'serve','--allow-source-root',str(Path.cwd())]
    # The runtime is shared by Blender and every agent session, so it must outlive
    # the agent process that happened to start it. Agent CLIs (e.g. Codex) run MCP
    # servers in a Windows job that kills its processes when the run ends; Blender
    # then loses its connection until the next run.
    if not (os.name=='nt' and _start_outside_job(command,root)):
        flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
        with open(root/'runtime.log','ab') as log:
            try:subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                                 creationflags=flags|getattr(subprocess,'CREATE_BREAKAWAY_FROM_JOB',0))
            except OSError:subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=log,stderr=log,creationflags=flags)
    for _ in range(80):
        try:client.call('capabilities');return
        except (DomainError,OSError):time.sleep(.1)
    raise DomainError('RUNTIME_OFFLINE','Runtime could not start; see runtime.log')

def public_tool(record):return {k:v for k,v in record.items() if not k.startswith('_')}

def invoke_raw(definition,args,client,task_mode=False):
    if '_action' in definition:
        control={k:args[k] for k in CONTROL if k in args};action_args={k:v for k,v in args.items() if k not in CONTROL}
        control.update(action=definition['_action'],arguments=action_args)
        if task_mode:control['wait_seconds']=0
        # Task mode returns at once and waits in the background instead.
        return wait_and_compact(client,'blender.submit',control,min_wait=0 if task_mode else MIN_AGENT_WAIT_SECONDS)
    if definition['_method']=='blender.job':
        return wait_and_compact(client,'blender.job',args,min_wait=0 if task_mode else MIN_AGENT_WAIT_SECONDS)
    return client.call(definition['_method'],args)

def poll_interval(elapsed):
    """Back off so long Blender work stays well under the runtime's per-job status limit."""
    return .5 if elapsed<10 else 1. if elapsed<60 else 3. if elapsed<120 else 5.

def cancel_job(name,raw,client):
    """Best effort: a job Blender has not started is cancelled; running Blender code cannot be interrupted."""
    if name in ASYNC_ASSET or not raw.get('operation_id'):return
    try:client.call('blender.cancel',{'operation_id':raw['operation_id'],'instance_id':raw.get('instance_id')})
    except (DomainError,OSError):pass

def wait_async(name,raw,client,cancel,deadline):
    """Wait for a task's job until its own lifetime ends, not a fixed poll count."""
    started=time.monotonic();polls=0
    while isinstance(raw,dict) and raw.get('status') in ('queued','running'):
        if cancel.is_set():
            cancel_job(name,raw,client);raise DomainError('TASK_CANCELLED','Task cancelled by the user')
        if time.monotonic()>=deadline:
            cancel_job(name,raw,client);raise DomainError('TASK_EXPIRED','Task exceeded its lifetime')
        if polls>=MAX_TASK_POLLS:raise DomainError('POLL_LIMIT','Task exceeded the polling limit')
        cancel.wait(min(poll_interval(time.monotonic()-started),max(0,deadline-time.monotonic())));polls+=1
        if cancel.is_set():continue
        if name in ASYNC_ASSET:raw=client.call('assets.job',{'job_id':raw['job_id']})
        elif raw.get('operation_id'):
            # Compact like a direct call; the raw runtime receipt carries internal fields.
            raw=wait_and_compact(client,'blender.job',{'operation_id':raw['operation_id'],'instance_id':raw.get('instance_id'),
                                                        'internal':True,'wait_seconds':0,'repeat_result':True})
        else:break
    return raw

IMAGE_SUFFIXES={'.png','.jpg','.jpeg','.webp'}
MAX_IMAGE_BYTES=20*1024*1024
# Agent clients cap one tool result at about 1 MiB (Codex turns anything larger into
# truncated text), so full-size renders are sent as a smaller JPEG preview.
MAX_INLINE_IMAGE_BYTES=700_000
# The whole serialized tool result (its content list and structuredContent together, as
# the client receives them) stays under this, below the ~1 MiB client cap.
MAX_RESPONSE_BYTES=1_000_000
# All images of one result together (multi-view captures): split evenly, with smaller
# previews or file references for what does not fit. Base64 characters, not raw bytes.
# tool_result lowers it further by what the result's text takes.
MAX_RESULT_IMAGE_CHARS=900_000
PREVIEW_SIDES=(1600,1280,1024,768)

def shrink_image(data,limit=MAX_INLINE_IMAGE_BYTES):
    """JPEG preview under `limit` bytes, or None when Pillow is unavailable or cannot reach it."""
    try:
        from io import BytesIO
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(BytesIO(data)) as source:
            image=source.convert('RGB');size=image.size
        for side in (*PREVIEW_SIDES,640,512,384,256):
            for quality in (85,70):
                preview=image.copy();preview.thumbnail((side,side))
                out=BytesIO();preview.save(out,'JPEG',quality=quality)
                if out.tell()<=limit:return out.getvalue(),size,preview.size
    except Exception:
        return None
    return None

def inline_artifact_image(data,mime,structured):
    """Content for an image artifact that fits in one agent tool result."""
    if len(data)<=MAX_INLINE_IMAGE_BYTES:
        return [{'type':'image','data':base64.b64encode(data).decode(),'mimeType':mime}]
    shrunk=shrink_image(data)
    if shrunk:
        preview,(w,h),(pw,ph)=shrunk
        structured['note']=f'Full image is {w}x{h} ({len(data):,} bytes); returned a {pw}x{ph} JPEG preview.'
        return [{'type':'image','data':base64.b64encode(preview).decode(),'mimeType':'image/jpeg'}]
    structured['note']=(f'Image is {len(data):,} bytes, too large to return to the agent. Inspect it with '
                        'capture_focused_view or capture_viewport, or save a smaller JPEG copy and read that.')
    return [{'type':'text','text':json.dumps(structured,ensure_ascii=False)}]

def image_data(entry,root):
    """Base64 for one image result entry.

    Blender returns captures by file path so large renders never cross the
    1 MiB runtime control channel. Only image files inside the runtime data
    directory are read; inline data from older add-ons is still accepted.
    """
    if entry.get('data'):return entry['data']
    path=entry.get('path') or entry.get('image_path')
    if not isinstance(path,str) or root is None:return None
    try:
        file=Path(path).resolve()
        if (not file.is_relative_to(Path(root).resolve()) or file.suffix.lower() not in IMAGE_SUFFIXES
                or not file.is_file() or file.stat().st_size>MAX_IMAGE_BYTES):return None
        return base64.b64encode(file.read_bytes()).decode()
    except (OSError,ValueError):return None

def bounded_images(entries,root,total=MAX_RESULT_IMAGE_CHARS):
    """Image content for one result, within `total` base64 characters across all images.

    Each image gets an even share. One over its share is replaced by a smaller JPEG
    preview, or, when that is impossible, by a reference to its file, which stays on
    disk at full size. Returns (content, notes about changed images or [], the path of
    each content item, in order).
    """
    loaded=[(entry,image_data(entry,root) if isinstance(entry,dict) else None) for entry in entries]
    present=[(entry,data) for entry,data in loaded if data]
    content,notes,paths=[],[],[]
    share=total//max(1,len(present))
    for entry,data in present:
        mime=entry.get('mime_type','image/jpeg')
        path=entry.get('path') or entry.get('image_path')
        limit=min(share,(MAX_INLINE_IMAGE_BYTES*4)//3)
        if len(data)<=limit:
            content.append({'type':'image','data':data,'mimeType':mime});paths.append(path);continue
        shrunk=shrink_image(base64.b64decode(data),(limit*3)//4)
        if shrunk:
            preview,(w,h),(pw,ph)=shrunk
            content.append({'type':'image','data':base64.b64encode(preview).decode(),'mimeType':'image/jpeg'})
            paths.append(path)
            notes.append({'path':path,'returned':f'{pw}x{ph} JPEG preview of {w}x{h}'})
        else:
            notes.append({'path':path,'returned':'file reference only (too large for this response)'})
    return content,notes,paths

def response_size(content,structured):
    """Bytes of the result as sent: the content list and structuredContent, serialized as write() does."""
    return len(json.dumps({'content':content,'structuredContent':structured},ensure_ascii=True))

# A result whose text alone does not fit is written to this folder of the runtime data
# directory (one JSON file each, newest KEEP_RESULTS kept) and replaced by a short summary
# naming the file; blendrelay_read_artifact reads it back in pages of at most TEXT_PAGE_BYTES.
RESULTS_DIR='results';KEEP_RESULTS=50;TEXT_PAGE_BYTES=300_000;PREVIEW_CHARS=2000

def _prune_results(folder):
    files=sorted(folder.glob('*.json'),key=lambda f:f.stat().st_mtime,reverse=True)
    for old in files[KEEP_RESULTS:]:
        try:old.unlink()
        except OSError:pass

def spill_result(raw,result,root):
    """`raw` with `result` replaced by a short summary; the full result goes to a file when `root` is known."""
    text=json.dumps(result,ensure_ascii=False)
    summary={'oversized':True,'bytes':len(text.encode('utf-8')),'preview':text[:PREVIEW_CHARS]}
    if isinstance(result,dict):summary['keys']=[str(k)[:100] for k in list(result)[:50]]
    path=None
    if root is not None:
        try:
            folder=Path(root)/RESULTS_DIR;folder.mkdir(parents=True,exist_ok=True)
            name=''.join(c if c.isalnum() or c in '-_' else '_' for c in str(raw.get('operation_id') or 'result'))[:80]
            path=folder/f'{name}-{uuid.uuid4().hex[:8]}.json'
            temporary=path.with_suffix('.tmp');temporary.write_text(text,encoding='utf-8');temporary.replace(path)
            _prune_results(folder)
        except OSError:path=None
    if path:
        summary.update(path=str(path),next_step='Too large to return here. Read the full result with blendrelay_read_artifact '
                       '(path, then offset=next_offset for each further page), or return a smaller result next time.')
    else:
        summary['next_step']='Too large to return. Return a smaller result (summarise or page the data).'
    return dict(raw,result=summary)

def _utf8_cut(data,size):
    """The largest cut at or below `size` that does not split a UTF-8 character."""
    if size>=len(data):return len(data)
    while size>0 and (data[size]&0xC0)==0x80:size-=1
    return size

def _whole_characters(data):
    """`data` without a trailing incomplete UTF-8 character."""
    for back in range(1,min(4,len(data))+1):
        byte=data[-back]
        if byte&0xC0!=0x80:
            need=1 if byte<0x80 else 2 if byte>>5==6 else 3 if byte>>4==14 else 4
            return data if need<=back else data[:-back]
    return data

def text_page(data,structured,limit=MAX_RESPONSE_BYTES):
    """Text content for bytes read from `structured['offset']`, cut so the whole response fits `limit`."""
    if not structured.get('eof'):data=_whole_characters(data)
    start=structured.get('offset',0);size=len(data)
    while True:
        cut=_utf8_cut(data,size)
        out=dict(structured,offset=start,eof=bool(structured.get('eof')) and cut==len(data))
        if not out['eof']:
            out['next_offset']=start+cut
            out['note']=f'Bytes {start:,} to {start+cut:,} of {structured.get("total_bytes",0):,}. Read on with offset={start+cut}.'
        content=[{'type':'text','text':data[:cut].decode('utf-8',errors='replace')}]
        if response_size(content,out)<=limit or cut<=1:return content,out
        size=cut//2

def _fit_response(images,paths,notes,raw,result,limit):
    images,paths,notes=list(images),list(paths),list(notes)
    while True:
        final=dict(raw,result=dict(result,image_budget=notes) if notes else dict(result))
        content=images+[{'type':'text','text':json.dumps(final,ensure_ascii=False)}]
        size=response_size(content,final)
        if not images or size<=limit:return content,final,size
        largest=max(range(len(images)),key=lambda i:len(images[i]['data']))
        images.pop(largest);path=paths.pop(largest)
        notes=[note for note in notes if note.get('path')!=path or path is None]
        notes.append({'path':path,'returned':'file reference only (response size limit)'})

def fit_response(images,paths,notes,raw,result,limit=MAX_RESPONSE_BYTES):
    """(content, structured) under `limit` bytes: the largest image is dropped (its file stays on disk
    and is named in result.image_budget) until the whole serialized result fits. Text that alone is
    over `limit` is left to bound_result."""
    return _fit_response(images,paths,notes,raw,result,limit)[:2]

# Last resort when a result is still over the limit after images are dropped and its result is set
# aside (e.g. a huge error or next_step around it): a compact, schema-valid stand-in that keeps the
# job's id and status and names files that already exist. Nothing is written for it.
MAX_FILE_REFS=20;MAX_KEPT_TEXT=200;MAX_ERROR_TEXT=500
# Fields kept when the tool's schema is unknown (write()): those of job results.
JOB_FIELDS=('operation_id','job_id','instance_id','action','status','error','result','next_step','created_at','unchanged')

def _file_refs(result):
    """Paths of files the (possibly already compacted) result names, at most MAX_FILE_REFS."""
    refs=[]
    if not isinstance(result,dict):return refs
    items=[result]+[item for key in ('image_budget','images','files') if isinstance(result.get(key),list)
                    for item in result[key][:200]]
    for item in items:
        values=[item] if isinstance(item,str) else [item.get(k) for k in ('path','image_path')] if isinstance(item,dict) else []
        for value in values:
            if isinstance(value,str) and 0<len(value)<=1000 and value not in refs:
                refs.append(value)
                if len(refs)>=MAX_FILE_REFS:return refs
    return refs

def compact_structured(structured,size,schema=None):
    """A small stand-in for `structured` (a result of `size` bytes), valid for `schema`, or None
    when a required field cannot be kept."""
    properties=(schema or {}).get('properties')
    allowed=set(properties) if properties is not None else set(JOB_FIELDS)
    out={}
    for key,value in structured.items():
        if key not in allowed or key=='result':continue
        if key=='error' and isinstance(value,dict):
            out[key]={k:str(value[k])[:MAX_ERROR_TEXT] for k in ('code','message') if k in value}
        elif key=='error' and isinstance(value,str):out[key]=value[:MAX_ERROR_TEXT]
        elif value is None or isinstance(value,(bool,int,float)) or (isinstance(value,str) and len(value)<=MAX_KEPT_TEXT):
            out[key]=value
    if 'result' in allowed and (properties is not None or 'result' in structured):
        original=structured.get('result')
        result={'truncated':True,'bytes':size}
        spilled=isinstance(original,dict) and original.get('oversized') and isinstance(original.get('path'),str)
        if spilled:result['path']=original['path']
        refs=[ref for ref in _file_refs(original) if ref!=result.get('path')]
        if refs:result['files']=refs
        result['next_step']=('The result was too large to return and was left out. '
                             +('Read the full result with blendrelay_read_artifact (path, then offset=next_offset '
                               'for each further page). ' if spilled else '')
                             +('Files listed in files stay on disk. ' if refs else '')
                             +'Return a smaller result next time.')
        out['result']=result
    if any(key in structured and key not in out for key in (schema or {}).get('required',())):return None
    return out

def bound_result(content,structured,size,schema,limit=None):
    """(content, structured) unchanged when `size` fits `limit`; otherwise the compact stand-in."""
    limit=MAX_RESPONSE_BYTES if limit is None else limit
    if size<=limit or not isinstance(structured,dict):return content,structured
    compact=compact_structured(structured,size,schema)
    if compact is None:raise DomainError('RESULT_TOO_LARGE',f'The result ({size:,} bytes) is too large to return')
    return [{'type':'text','text':json.dumps(compact,ensure_ascii=False)}],compact

def tool_result(name,raw,root=None):
    if name=='blendrelay_blender_sessions' and isinstance(raw,list):raw={'sessions':raw}
    structured=raw
    result=raw.get('result') if isinstance(raw,dict) else None
    if isinstance(result,dict) and (result.get('images') or result.get('image') or result.get('image_path')):
        entries=(result['images'] if isinstance(result.get('images'),list) else
                 [{'data':result.get('image'),'path':result.get('image_path'),'mime_type':result.get('mime_type','image/png')}])
        structured=dict(raw);plain={k:v for k,v in result.items() if k not in ('images','image')}
        # Room for images: what the response limit leaves after the text, which is sent twice
        # (as text content and as structuredContent), with some room for budget notes.
        text_bytes=response_size([{'type':'text','text':json.dumps(dict(raw,result=plain),ensure_ascii=False)}],
                                 dict(raw,result=plain))
        if text_bytes>MAX_RESPONSE_BYTES-1024:  # The text alone does not fit: set it aside, keep the images.
            raw=spill_result(raw,plain,root);plain=raw['result']
            text_bytes=response_size([{'type':'text','text':json.dumps(raw,ensure_ascii=False)}],raw)
        room=MAX_RESPONSE_BYTES-text_bytes-300*len(entries)-1024
        images,budgeted,paths=bounded_images(entries,root,max(0,min(MAX_RESULT_IMAGE_CHARS,room)))
        content,structured,size=_fit_response(images,paths,budgeted,raw,plain,MAX_RESPONSE_BYTES)
        content,structured=bound_result(content,structured,size,TOOLS[name]['outputSchema'])
    elif name == 'blendrelay_read_artifact':
        data=base64.b64decode(raw['data']);mime=raw['mime_type'];structured={k:v for k,v in raw.items() if k!='data'}
        if mime.startswith('image/'):content=inline_artifact_image(data,mime,structured)
        else:content,structured=text_page(data,structured)
    else:
        content=[{'type':'text','text':json.dumps(raw,ensure_ascii=False)}]
        # Results are bounded where they are made (Blender caps each at ~900 KB), but the text is
        # sent twice (content and structuredContent); one that does not fit is set aside whole.
        if isinstance(raw,dict) and 'result' in raw and response_size(content,raw)>MAX_RESPONSE_BYTES:
            raw=structured=spill_result(raw,raw['result'],root)
            content=[{'type':'text','text':json.dumps(raw,ensure_ascii=False)}]
            # The fields around the result (a huge error, say) can still be over the limit.
            content,structured=bound_result(content,structured,response_size(content,structured),TOOLS[name]['outputSchema'])
    failed=isinstance(raw,dict) and raw.get('status') in ('failed','interrupted','cancelled')
    validate(structured,TOOLS[name]['outputSchema'],path='structuredContent')
    return {'resultType':'complete','content':content,'structuredContent':structured,'isError':failed}

def call_tool(name,args,client,task_mode=False,cancel=None,deadline=None):
    definition=TOOLS.get(name)
    if name not in PUBLIC_TOOLS or definition is None:raise DomainError('UNKNOWN_TOOL',str(name))
    validate(args,definition['inputSchema'])
    if name in BUDGET_TOOLS:
        kind=('poll' if name in ('blendrelay_blender_job','asset_job') else
              'asset' if name=='import_asset' else
              'edit' if definition['annotations']['destructiveHint'] else 'read')
        client.call('budget.claim',{'kind':kind,'instance_id':args.get('instance_id'),
                    'operation_id':args.get('operation_id') or args.get('job_id')})
    raw=invoke_raw(definition,args,client,task_mode)
    if name in BUDGET_TOOLS and kind in ('edit','asset'):
        accepted = (isinstance(raw,dict) and (raw.get('operation_id') or raw.get('job_id'))
                    and raw.get('status') not in ('failed','interrupted','cancelled'))
        if accepted:
            client.call('budget.commit',{'kind':kind,'instance_id':args.get('instance_id') or raw.get('instance_id')})
    if name == 'blendrelay_read_artifact' and isinstance(raw,dict):
        start=args.get('offset',0);image=raw['mime_type'].startswith('image/')
        if image and start:raise DomainError('INVALID_RANGE','offset is for text results; images are read whole')
        chunks=[base64.b64decode(raw['data'])]
        # Images are read whole (a preview is made if needed); text one page at a time.
        while not raw.get('eof') and (image or sum(len(c) for c in chunks)<TEXT_PAGE_BYTES):
            raw=client.call('artifact.read',{'path':args['path'],'offset':start+sum(len(c) for c in chunks)})
            chunks.append(base64.b64decode(raw['data']))
        data=b''.join(chunks)
        if not image:data=data[:_utf8_cut(data,TEXT_PAGE_BYTES)]
        raw=dict(raw,data=base64.b64encode(data).decode(),offset=start,eof=start+len(data)>=raw.get('total_bytes',0))
    if task_mode:raw=wait_async(name,raw,client,cancel,deadline)
    return tool_result(name,raw,getattr(client,'root',None))

def now():return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def cleanup_tasks():
    current=time.time()*1000
    for key in list(TASKS):
        if current-TASKS[key]['created_ms']>TASKS[key]['ttl']:TASKS.pop(key,None)
def task_view(task):return {k:task[k] for k in ('taskId','status','statusMessage','createdAt','lastUpdatedAt','ttl','pollInterval')}

def create_task(name,args,request,client):
    definition=TOOLS[name]
    if definition['execution']['taskSupport']!='optional':raise DomainError('TASK_NOT_SUPPORTED',name)
    ttl=request.get('ttl',600000)
    if isinstance(ttl,bool) or not isinstance(ttl,int) or not 10000<=ttl<=MAX_TASK_TTL:raise DomainError('INVALID_TASK_TTL',f'ttl must be 10000–{MAX_TASK_TTL} ms')
    with TASK_LOCK:
        cleanup_tasks()
        if sum(t['status']=='working' for t in TASKS.values())>=MAX_TASKS:raise DomainError('TASK_LIMIT','Too many BlendRelay tasks are running')
        task_id=uuid.uuid4().hex;stamp=now();cancel=threading.Event();done=threading.Event()
        task={'taskId':task_id,'status':'working','statusMessage':'BlendRelay operation is running.','createdAt':stamp,
              'lastUpdatedAt':stamp,'ttl':ttl,'pollInterval':1000,'created_ms':time.time()*1000,
              'cancel':cancel,'done':done,'result':None}
        TASKS[task_id]=task
    def worker():
        try:
            result=call_tool(name,args,client,True,cancel,time.monotonic()+ttl/1000)
            status='cancelled' if cancel.is_set() else 'failed' if result.get('isError') else 'completed';message='BlendRelay operation finished.'
        except Exception as error:
            result={'resultType':'complete','content':[{'type':'text','text':str(error)}],'isError':True}
            status='cancelled' if cancel.is_set() else 'failed';message=str(error)[:300]
        with TASK_LOCK:
            if task_id in TASKS and TASKS[task_id]['status']=='working':TASKS[task_id].update(status=status,statusMessage=message,lastUpdatedAt=now(),result=result)
        done.set()
    threading.Thread(target=worker,name='BlendRelay-MCP-task',daemon=True).start()
    return {'task':task_view(task),'_meta':{'io.modelcontextprotocol/model-immediate-response':'BlendRelay is working in Blender.'}}

def capabilities(protocol=LATEST_PROTOCOL):
    result={'tools':{'listChanged':False}}
    if protocol in LEGACY_PROTOCOLS:result['tasks']={'list':{},'cancel':{},'requests':{'tools':{'call':{}}}}
    else:result['extensions']={'io.modelcontextprotocol/tasks':{'version':'2026-07-28'}}
    return result
def discover():
    # The 2026-07-28 DiscoverResult: supportedVersions, not protocolVersion, and serverInfo in _meta. A reply shaped
    # like an initialize result makes current clients (Codex) reject the handshake and drop every tool.
    return {'resultType':'complete','supportedVersions':[LATEST_PROTOCOL],'capabilities':capabilities(),'instructions':INSTRUCTIONS,
            'ttlMs':300000,'cacheScope':'public','_meta':{'io.modelcontextprotocol/serverInfo':SERVER_INFO}}

def handle(message,client):
    method=message.get('method');params=message.get('params') or {}
    if not isinstance(params,dict):raise DomainError('INVALID_ARGUMENTS','params must be an object')
    if method=='initialize':
        requested=params.get('protocolVersion','2025-11-25');version=requested if requested in LEGACY_PROTOCOLS else '2025-11-25'
        return {'protocolVersion':version,'capabilities':capabilities(version),'serverInfo':SERVER_INFO,'instructions':INSTRUCTIONS}
    if method=='server/discover':return discover()
    if method=='ping':return {}
    if method=='tools/list':return {'resultType':'complete','tools':[public_tool(TOOLS[n]) for n in PUBLIC_TOOLS],'ttlMs':300000,'cacheScope':'public'}
    if method=='tools/call':
        name=params.get('name');args=params.get('arguments',{})
        if name not in PUBLIC_TOOLS:raise DomainError('UNKNOWN_TOOL',str(name))
        request=params.get('task')
        if request is not None:
            if not isinstance(request,dict):raise DomainError('INVALID_ARGUMENTS','task must be an object')
            return create_task(name,args,request,client)
        try:return call_tool(name,args,client)
        except (DomainError,OSError,ValueError,SchemaError) as error:
            detail=error.as_dict() if isinstance(error,DomainError) else {'code':'INVALID_ARGUMENTS','message':str(error)}
            return {'resultType':'complete','content':[{'type':'text','text':json.dumps(detail)}],'structuredContent':detail,'isError':True}
    if method in ('tasks/get','tasks/result','tasks/cancel'):
        task_id=params.get('taskId')
        with TASK_LOCK:cleanup_tasks();task=TASKS.get(task_id)
        if not task:raise DomainError('UNKNOWN_TASK',str(task_id))
        if method=='tasks/cancel':
            task['cancel'].set()
            if task['status']=='working':task.update(status='cancelled',statusMessage='Cancelled by user.',lastUpdatedAt=now())
            task['done'].set()
            return task_view(task)
        if method=='tasks/get':return task_view(task)
        if task['status']=='working':
            remaining=max(0,(task['created_ms']+task['ttl']-time.time()*1000)/1000)
            task['done'].wait(remaining)
            with TASK_LOCK:
                task=TASKS.get(task_id)
                if task and task['status']=='working':
                    task['cancel'].set();task.update(status='failed',statusMessage='Task lifetime expired.',lastUpdatedAt=now())
        if not task:raise DomainError('UNKNOWN_TASK',str(task_id))
        result=task['result'] or {'resultType':'complete','content':[{'type':'text','text':task['statusMessage']}],'isError':True}
        result.setdefault('_meta',{})['io.modelcontextprotocol/related-task']={'taskId':task_id};return result
    if method=='tasks/list':
        with TASK_LOCK:cleanup_tasks();return {'tasks':[task_view(t) for t in TASKS.values()]}
    raise DomainError('METHOD_NOT_FOUND',str(method))

def request_protocol(message):
    params=message.get('params') or {};meta=params.get('_meta',{}) if isinstance(params,dict) else {}
    return meta.get('io.modelcontextprotocol/protocolVersion')
def validate_envelope(message):
    if not isinstance(message,dict) or message.get('jsonrpc')!='2.0':raise DomainError('INVALID_REQUEST','Expected a JSON-RPC 2.0 object')
    if 'id' in message and (message['id'] is None or isinstance(message['id'],bool) or not isinstance(message['id'],(str,int))):raise DomainError('INVALID_REQUEST','Request id must be a string or integer')
    if not isinstance(message.get('method'),str):raise DomainError('INVALID_REQUEST','method must be a string')
    if request_protocol(message)==LATEST_PROTOCOL and message['method']!='server/discover':
        meta=(message.get('params') or {}).get('_meta',{})
        if not isinstance(meta.get('io.modelcontextprotocol/clientCapabilities'),dict):raise DomainError('INVALID_ARGUMENTS','2026 requests require clientCapabilities in _meta')
def error_code(error):
    if isinstance(error,DomainError):
        if error.code=='METHOD_NOT_FOUND':return -32601
        if error.code=='INVALID_REQUEST':return -32600
        if error.code.startswith('INVALID_') or error.code in ('UNKNOWN_TOOL','UNKNOWN_TASK'):return -32602
        return -32000
    if isinstance(error,json.JSONDecodeError):return -32700
    return -32603

# Requests that can wait on Blender run on worker threads, so ping, tasks/get and
# tasks/cancel are answered while a tool call or tasks/result is still waiting.
BLOCKING_METHODS={'tools/call','tasks/result'};MAX_INFLIGHT=16;SHUTDOWN_GRACE=35
OUTPUT_LOCK=threading.Lock();INFLIGHT=threading.BoundedSemaphore(MAX_INFLIGHT)

def respond(message,client):
    try:
        result=handle(message,client)
        if request_protocol(message)==LATEST_PROTOCOL and isinstance(result,dict):result.setdefault('_meta',{})['io.modelcontextprotocol/serverInfo']=SERVER_INFO
        return {'jsonrpc':'2.0','id':message['id'],'result':result}
    except Exception as error:
        return {'jsonrpc':'2.0','id':message.get('id'),'error':{'code':error_code(error),'message':str(error)}}

# One JSON-RPC line, envelope and newline included, stays within 1 MiB. tool_result already keeps
# content and structuredContent under MAX_RESPONSE_BYTES; this catches the rest (a huge id or _meta).
MAX_MESSAGE_BYTES=1024*1024-2  # Reserve CRLF on Windows.

def bounded_message(response,size):
    """A replacement for a `response` whose line is `size` bytes, over MAX_MESSAGE_BYTES."""
    def fits(message):return len(json.dumps(message,ensure_ascii=True))<=MAX_MESSAGE_BYTES
    result=response.get('result')
    structured=result.get('structuredContent') if isinstance(result,dict) else None
    if (isinstance(structured,dict) and 'status' in structured
            and ('operation_id' in structured or 'job_id' in structured)):
        compact=compact_structured(structured,size)
        out={'resultType':'complete','content':[{'type':'text','text':json.dumps(compact,ensure_ascii=False)}],
             'structuredContent':compact,'isError':bool(result.get('isError'))}
        meta=result.get('_meta')
        if isinstance(meta,dict) and len(json.dumps(meta,ensure_ascii=True))<=4096:out['_meta']=meta
        message={'jsonrpc':'2.0','id':response.get('id'),'result':out}
        if fits(message):return message
    message={'jsonrpc':'2.0','id':response.get('id'),'error':{'code':-32603,'message':f'Response too large ({size:,} bytes)'}}
    return message if fits(message) else dict(message,id=None)

def write(response):
    line=json.dumps(response,ensure_ascii=True)
    if len(line)>MAX_MESSAGE_BYTES:line=json.dumps(bounded_message(response,len(line)),ensure_ascii=True)
    with OUTPUT_LOCK:print(line,flush=True)

class RuntimeStarter:
    """Start the runtime in the background so initialize and tools/list answer at once.

    Agent CLIs list a server's tools only if it answers within a short startup
    window; starting the runtime first used to take ~2 s and the tools vanished.
    Requests that need Blender wait for the start to finish instead."""
    def __init__(self,root,enabled=True):
        self.root=root;self.ready=not enabled;self.lock=threading.Lock();self.thread=None
        if enabled:
            self.thread=threading.Thread(target=self._start,name='BlendRelay-runtime-start',daemon=True);self.thread.start()
    def _start(self):
        try:ensure_runtime(self.root);self.ready=True
        except Exception:pass  # wait() retries and reports the failure on the first request that needs it
    def wait(self):
        if self.ready:return
        self.thread.join(timeout=RUNTIME_START_TIMEOUT)
        with self.lock:
            if not self.ready:ensure_runtime(self.root);self.ready=True

RUNTIME_START_TIMEOUT=15

def respond_async(message,client,starter=None):
    try:
        if starter is not None:
            try:starter.wait()
            except Exception:pass  # the request itself then fails with the usual runtime-offline error
        write(respond(message,client))
    finally:INFLIGHT.release()

TERMINAL_HINT=('BlendRelay MCP server is running and waiting for an MCP client on stdin.\n'
               'Add it to your agent (see the README), or run "blendrelay-mcp doctor" to check your setup.\n'
               'Press Ctrl+C to exit.')

def interactive(stream):
    try:return stream.isatty()
    except (AttributeError,ValueError,OSError):return False

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--data-dir',default=str(data_dir()));parser.add_argument('--no-autostart',action='store_true');args=parser.parse_args()
    # Started by hand in a terminal rather than by an MCP client: say so on stderr
    # (stdout stays reserved for JSON-RPC).
    if interactive(sys.stdin):print(TERMINAL_HINT,file=sys.stderr,flush=True)
    starter=RuntimeStarter(args.data_dir,enabled=not args.no_autostart)
    client=Client(args.data_dir)
    workers=[]
    for line in sys.stdin:
        if not line.strip():continue  # blank lines (e.g. Enter in a terminal) carry no message
        message=None
        try:
            if len(line)>1024*1024:raise DomainError('INVALID_REQUEST','Input exceeds 1 MiB')
            message=json.loads(line);validate_envelope(message)
            if 'id' not in message:continue
        except Exception as error:
            write({'jsonrpc':'2.0','id':message.get('id') if isinstance(message,dict) else None,'error':{'code':error_code(error),'message':str(error)}})
            continue
        if message['method'] in BLOCKING_METHODS:
            if not INFLIGHT.acquire(blocking=False):
                write({'jsonrpc':'2.0','id':message['id'],'error':{'code':-32000,'message':f'Too many concurrent BlendRelay requests (limit {MAX_INFLIGHT})'}})
                continue
            worker=threading.Thread(target=respond_async,args=(message,client,starter),name='BlendRelay-MCP-request',daemon=True)
            worker.start();workers=[w for w in workers if w.is_alive()]+[worker]
        else:write(respond(message,client))
    # Finish answers already in progress when the client closes stdin, within
    # one overall limit (a tool call waits at most 30 s for Blender).
    deadline=time.monotonic()+SHUTDOWN_GRACE
    for worker in workers:worker.join(timeout=max(0,deadline-time.monotonic()))

if __name__=='__main__':main()
