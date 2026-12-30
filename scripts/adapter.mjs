// Node permission mode. No shell, remote endpoint, live DB writer or CLI import.
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';
import {join} from 'node:path';
import {readFileSync} from 'node:fs';
const args=JSON.parse(readFileSync(0,'utf8'));
const get = file=>import(pathToFileURL(join(args.runtime,'pass-the-thread','src',file+'.ts')));
const tx=createRequire(import.meta.url)(join(args.runtime,'node_modules/txcript/pkg/txcript.js'));
const emit=data=>process.stdout.write(JSON.stringify(data));
async function run(){
 if(args.action==='registry')return tx.harnesses();
 if(args.action==='source-audit'){
   const tool=rel=>import(pathToFileURL(join(args.runtime,'transcript28',rel)));
   const platform=await tool('Sertelegger--claude-sesh-mover/dist/platform.js');
   const encoded=platform.encodeProjectPath(args.cwd);
   const bridge=await tool('bohdanpodvirnyi--agent-session-bridge/packages/core/src/converters.ts');
   const isCodex=args.host==='codex';
   const api=await tool('saieeshb--unabridged/lib/'+(isCodex?'codex':'parse')+'.mjs');
   const {records,bad}=isCodex?api.readCodexRecords(args.file):api.readJsonl(args.file);
   if(bad)throw new Error('incomplete source');
   const map=isCodex?bridge.convertCodexItemToNormalized:bridge.convertClaudeLineToNormalized;
   const kinds=Object.create(null);
   for(const record of records){
     if(isCodex&&record.payload?.type==='message'&&!['user','assistant'].includes(record.payload?.role))continue;
     const item=map(record);
     for(const block of item?.content??[]){
       const type=block.type;
       if(['text','image','tool_call','tool_result','thinking'].includes(type))kinds[type]=(kinds[type]??0)+1;
     }
   }
   const opts={subagents:false,inlinePersisted:false};
   const model=isCodex?api.loadCodexSession(args.file,opts):api.loadSession(args.file,opts);
   const {prompts,assistantMessages,images,toolCalls,toolErrors,subagents,compactions}=model.stats;
   const report={encoded,records:records.length,kinds,prompts,assistantMessages,images,toolCalls,toolErrors,subagents,compactions};
   if(isCodex){
     const {CodexSourceReader}=await tool('Jettlin927--agentcarry/dist/adapters/codex/source-reader.js');
     const reader=new CodexSourceReader({sessionRoot:args.runtime});
     const {snapshot,events}=await reader.capture({agent:reader.agent,path:args.file});
     if(snapshot.changedDuringCapture||snapshot.trailingFragmentIgnored||snapshot.sha256!==args.pin)
       throw new Error('unstable source');
     report.capturedBytes=snapshot.byteLength;
     report.attachmentEvents=events.filter(e=>e.kind==='attachment').length;
   }
   return report;
 }
 if(args.action==='threadpass'){
   const source=file=>import(pathToFileURL(join(args.tools,'pass-the-thread','src',file+'.ts')));
   const session=(await source('codex-source')).parseRollout(args.file);
   if(!session || session.desktopThreadId!==args.id ||
       (/^[0-9a-f]{8}-[0-9a-f-]{27}$/i.test(session.sessionId) && session.sessionId!==args.id))
     throw new Error('session mismatch');
   const bundle=(await source('codex-to-ir')).codexRolloutToBridgeBundle(session);
   const renderer=await source('claude-forward-target');
   const rows=renderer.renderForwardClaudeTranscript({...session,sessionId:args.key,cwd:args.cwd},
     bundle,{renderMode:'semantic',goalMode:'skip'});
   return {id:args.key,body:rows.map(r=>JSON.stringify(r)+'\n').join(''),
     notices:rows.filter(r=>r.isMeta).length};
 }
 if(args.action==='desktop'){
   const api=await get('claude-desktop-source');
   const d=api.inventoryClaudeDesktop(args.home,args.workspace);
   return {sessions:d.sessions.map(s=>({sessionId:s.sessionId,wrapperSessionId:s.wrapperSessionId,cliSessionId:s.cliSessionId,archiveState:s.archiveState,transcriptStatus:s.transcriptStatus})),unreadable:d.unreadableRecords.length};
 }
 if(args.action==='project')return tx.fromCommon(JSON.stringify(args.common),args.to);
 const raw=readFileSync(args.file,'utf8');
 const common=JSON.parse(tx.toCommon(raw,args.from));
 const result={common};
 if(args.from==='claude_code'||args.from==='codex'){
   const bridge=args.from==='claude_code'?
    (await get('claude-to-ir')).claudeTranscriptToIr((await get('claude-source')).readClaudeJsonl(args.file)):
    (await get('codex-to-ir')).codexRolloutToBridgeBundle({sessionId:args.id,rolloutPath:args.file,cwd:args.cwd});
   const types={};
   for(const e of bridge.conversation.events){const k=e.kind??e.type??'unknown';types[k]=(types[k]||0)+1}
   result.envelopes=bridge.envelopes.length;
   result.events=types;
   result.identity=bridge.conversation.sourceSessionId;
 }
 return result;
}
run().then(emit).catch(e=>{process.stderr.write(e.name+' '+e.code);process.exitCode=1});
