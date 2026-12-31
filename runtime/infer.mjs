import {fileURLToPath} from "node:url";
import {pathToFileURL} from "node:url";
import {join,dirname} from "node:path";
import net from "node:net";
const deny=()=>{throw Error("Offline only")};
net.Socket.prototype.connect=deny;
globalThis.fetch=deny;
const home=process.argv[2]||dirname(fileURLToPath(import.meta.url));
const {getLlama,LlamaChatSession}=await import(pathToFileURL(join(home,"node_modules/node-llama-cpp/dist/index.js")).href);
let input = "";
process.stdin.setEncoding("utf8");
for await (const chunk of process.stdin) input += chunk;
const {prompt, system, schema, prefix} = JSON.parse(input);
const llama = await getLlama({gpu:false,build:"never",progressLogs:false});
const model = await llama.loadModel({modelPath:join(home,"qwen.gguf")});
const ctx = await model.createContext({contextSize:prefix?2048:8192,threads:6});
try {
    const chat = new LlamaChatSession({contextSequence:ctx.getSequence(), systemPrompt:system});
    const grammar = schema ? await llama.createGrammarForJsonSchema(schema) : undefined;
    let response = await chat.prompt(prompt,{grammar,temperature:0,maxTokens:prefix?90:2048,
      ...(prefix?{responsePrefix:prefix,customStopTriggers:[";"]}:{})});
    if(prefix&&response.startsWith(prefix))response=response.slice(prefix.length);
    console.log("AGENT_RESULT="+JSON.stringify(grammar ? grammar.parse(response) : response));
} finally {
    await ctx.dispose();
    await model.dispose();
    await llama.dispose();
}
