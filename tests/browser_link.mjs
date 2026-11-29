/* The page's browser link, run as it ships, against a device made of nothing.
 *
 *     node tests/browser_link.mjs
 *
 * The link is read out of web/index.html between its markers and run with the
 * JavaScript package the page vendors, so what is checked is the code a
 * browser runs. What stands in for the browser is the least it needs: a
 * Bluetooth device that answers the way a device answers and keeps its own
 * settings, the browser's storage for this page, its locks, and its timers.
 * What is left needing a real browser is the chooser and the radio.
 *
 * The device describes a window with every packet while its embeddings are
 * on, each time they are turned on around a value of its own, so the bouts
 * of a head training run are two states a head can tell apart. It takes a
 * head over its update service, checks it as a device checks one, refusing
 * one whose input is not as wide as the encoder it has loaded, and keeps it
 * in the slot it was sent to. Its update service behaves as the device does,
 * in everything an update meets: while
 * it writes to its memory it keeps 8 incoming messages and loses the rest, it
 * checks a firmware or model file at its first 32 bytes and again at FINISH,
 * holds two firmware copies and starts a new one on trial, restarts 200 ms
 * after it answers ACTIVATE, and stops its model while a model is sent.
 */
import { readFileSync, writeFileSync, mkdtempSync, rmSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { register } from 'node:module';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const PAGE = readFileSync(join(HERE, '..', 'web', 'index.html'), 'utf8');
const BEGIN = PAGE.indexOf('/* ==== the browser link:');
const END = PAGE.indexOf('/* ==== the browser link ends here ==== */');
if (BEGIN < 0 || END < 0) throw new Error('the page has no browser link between its markers');
const scratch = mkdtempSync(join(tmpdir(), 'cc-browser-link-'));
const module = join(scratch, 'link.mjs');
writeFileSync(module, PAGE.slice(BEGIN, END) + '\nexport { makeBrowserLink };\n');
const VENDOR = pathToFileURL(join(HERE, '..', 'web', 'vendor', 'intomind-sdk-1.4.5', 'index.js')).href;
/* A file of the person's own imports the package by its name. The page's
   import map resolves that to the copy the page carries, and here a resolve
   hook does, to the same file, so the file's module is the page's. */
register('data:text/javascript,' + encodeURIComponent(
  'let sdk;export function initialize(d){sdk=d}'
  + 'export function resolve(s,c,n){return s==="@intomind/sdk"?{url:sdk,shortCircuit:true}:n(s,c)}'), { data: VENDOR });
const { makeBrowserLink } = await import(pathToFileURL(module));
const pkg = await import(VENDOR);
const { crc32, sha256 } = await import(pathToFileURL(join(HERE, '..', 'web', 'vendor', 'intomind-sdk-1.4.5', 'digest.js')));
const npy = await import(pathToFileURL(join(HERE, '..', 'web', 'vendor', 'intomind-sdk-1.4.5', 'capture', 'npy.js')));
const zip = await import(pathToFileURL(join(HERE, '..', 'web', 'vendor', 'intomind-sdk-1.4.5', 'capture', 'zip.js')));
const P = pkg.protocol;

let passed = 0, failed = 0;
function check(name, ok, detail) {
  if (ok) { passed++; console.log(`  PASS  ${name}`); }
  else { failed++; console.log(`  FAIL  ${name}${detail === undefined ? '' : ': ' + detail}`); }
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(what, test, ms = 8000) {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await test()) return true; await sleep(20); }
  check(`in time: ${what}`, false, `not within ${ms} ms`);
  return false;
}

/* ------------------------------------------------------------ the device */
// The IntoMind One's device info, from the protocol's conformance vectors.
const ONE = '0104010402041840420f0020aa4400edf70700a0a1a2a3a4a5a6a7500101070001020304050607086000f401d00704200010f40000700400002006000000000000000000000000000000000003000000';

/* A characteristic as the device holds it: its value, what it does with a
   write, and the one subscription the browser holds for it, `bound`, the
   object of the page's that last truly subscribed, which hears every
   notification. */
class Char extends EventTarget {
  constructor(uuid, value) { super(); this.uuid = uuid; if (value) this.value = new DataView(value.buffer.slice(0)); this.writes = []; this.bound = null; }
  readValue() { return this.gate ? this.gate('read', this) : Promise.resolve(this.value); }
  writeValueWithResponse(v) { return this.write(v, true); }
  writeValueWithoutResponse(v) { return this.write(v, false); }
  startNotifications() { if (this.gate) return this.gate('notify', this); this.notifying = true; return Promise.resolve(this); }
  stopNotifications() { this.notifying = false; return Promise.resolve(this); }
  notify(bytes) {
    this.value = new DataView(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength));
    if (this.bound) this.bound.dispatchEvent(new Event('characteristicvaluechanged'));
  }
  write(v, response) {
    const b = new Uint8Array(v.buffer ? v.buffer.slice(v.byteOffset, v.byteOffset + v.byteLength) : v);
    this.writes.push(b);
    if (this.gate) return this.gate('write', this, b, response);
    if (this.onWrite) this.onWrite(b);
    return Promise.resolve();
  }
}
/* What the browser hands the page for a characteristic on one connection,
   as Chrome does, by what was measured. The browser holds one subscription
   per characteristic of a device, bound to the object that last truly
   subscribed. startNotifications() on another object of it while that
   subscription lives resolves at once and binds nothing. A link the device
   drops leaves the subscription alive, and stopNotifications() on an object
   of a dropped link rejects. After a reconnect the service and its
   characteristics are new objects, and stopNotifications() on a connected
   object ends the subscription. */
class Seen extends EventTarget {
  constructor(char, up) { super(); this.char = char; this.uuid = char.uuid; this.up = up; }
  get value() { return this.char.value; }
  readValue() { return this.char.readValue(); }
  writeValueWithResponse(v) { return this.char.write(v, true); }
  writeValueWithoutResponse(v) { return this.char.write(v, false); }
  startNotifications() {
    if (!this.up()) return Promise.reject(Object.assign(new Error('GATT Server is disconnected.'), { name: 'NetworkError' }));
    if (this.char.bound) return Promise.resolve(this);
    return this.char.startNotifications().then(() => { this.char.bound = this; return this; });
  }
  stopNotifications() {
    if (!this.up()) return Promise.reject(Object.assign(new Error('GATT Server is disconnected.'), { name: 'NetworkError' }));
    this.char.bound = null; this.char.notifying = false;
    return Promise.resolve(this);
  }
  // The device sends a notification on this characteristic, for a check that
  // reaches it through the page's own object.
  notify(bytes) { this.char.notify(bytes); }
}
/* How the stand-in keeps time, in milliseconds: one write of 4096 bytes to
   its memory, the host's system giving up on a request never answered, the
   restart after it answers ACTIVATE, and the time it is away restarting. */
const TIMING = { flash: 3, givesUp: 300, restart: 200, away: 300 };

const ENCODER = 'a7c61680d9a202db';
/* `hardware` is the hardware version its info reports, as hex, 1.1.7 as
   every One on firmware since 1.3.7 reports, or null for a device that
   reports none, whose info is the short layout of 0.1. */
function standIn({ id = 'stand-in-1', hw = 'a0a1a2a3a4a5a6a7', name = "Ada's Blue IntoMind One", bias = false, patch = 6, hardware = '010107' } = {}) {
  const s = {
    gainCode: P.GAIN_BY_CODE.indexOf(24), rateCode: 5, mode: 0, streaming: false, leadoff: false,
    indicator: 1, name: 'Ada', adjective: 'Blue', interval: 30, minimum: 4, origin: 0,
    stages: P.defaultChain(500), active: 1, predictions: false, embeddings: 0, index: 0,
    deviceTime: 1000000n, usb: false, loff: 0, fresh: true, connects: 0,
    // Control requests, by name, it leaves unanswered, those it refuses as
    // unsupported, those it answers busy, and those on which its link
    // drops, as a check sets them, and, by the name of each of those, the
    // requests it adds to it at its next start.
    silent: new Set(), refuses: new Set(), busy: new Set(), drops: new Set(), fromStart: {},
    // Whether it leaves its progress checks unanswered, and the
    // characteristics a write to which the browser refuses while the link
    // is up, as a check sets them.
    checksSilent: false, refusedWrites: new Set(),
    // The link to it, as a check sets it: null for one that carries every
    // write, as a link of 247 carries one of 244 bytes, or its size, as 104
    // or 23, and what the system does with a write longer than that size
    // less 3: 'refuses' it, as BlueZ does, 'drops' it with no sign, as
    // Chrome on a Mac does, or 'cuts' it to that length with no sign, as
    // Android documents. The browser reports no size for it.
    link: null,
    // The heads it holds, by slot: slot 0 its own, the others the person's.
    heads: new Map([[0, { slot: 0, state: 1, outDim: 2, headId: '0102030405060708', name: 'built in' }],
      [1, { slot: 1, state: 1, outDim: 3, headId: '1112131415161718', name: 'focus', encoderId: ENCODER }]]),
    // How many times its embeddings were turned on, the windows it sent by
    // index, a seed for their noise, and an update in progress.
    turnedOn: 0, sent: new Map(), seed: 20261102, update: null,
    // The width of the embeddings of the encoder it has loaded, as its info gives it.
    width: 96,
    // What it says of its battery and of how it started, how often it was
    // told to forget other computers, what its model reads, and its bias.
    battery: { millivolts: 3920, percent: 61, chargerState: 1 },
    boot: { activeSlot: 0, bootReason: 0, slotState: 1, bootCount: 6 },
    bonds: 0, input: { source: 0, stages: [] }, bias: 0,
    // Its two firmware copies, each a version and the security counter of
    // the file that put it there, a copy marked to start next, and the
    // starts of a copy on trial. The model, by its id, whether it works,
    // whether a model transfer stopped it, and new weights waiting for a
    // restart. Whether its Device Info claims a model, as composed when it
    // last started, and the last file it was carried.
    copies: [{ version: [1, 4, patch], counter: 4 }, { version: [1, 4, patch], counter: 4 }],
    marked: null, trialStarts: 0, model: ENCODER, modelWorks: true, modelStopped: false, newModel: null,
    claimed: true, lastImage: null, on: true,
    // What a test sets: the answer to ACTIVATE lost on the air, the answer
    // not sent at all, a confirmation that fails, the system refusing a
    // connection, a restart the host does not see until it closes the link
    // itself, a new copy that fails at every start, and a mark that does
    // not take. And the count each START answered with.
    activateAnswerLost: false, activateAnswerUnsent: false, confirmFails: false, refuseConnections: false,
    dropUnseen: false, newCopyCrashes: false, ignoresMark: false, starts: [],
    // A status ACTIVATE of a verified transfer is refused with, set by a
    // test, as the program's stand-in takes one.
    refuseActivate: null,
    // Update requests, by name, it loses as they arrive, as a test sets
    // them: never acted on and never answered, as a message beyond the 8
    // it keeps is lost, so the host's system gives up on the write.
    loses: new Set(),
    // A status FINISH of a transfer that holds every byte is refused with,
    // and no verdict, as the firmware refuses it when it cannot write the
    // last of the file to its memory, flash, or holds no transfer, no
    // transfer, and then it holds none, as the program's stand-in takes one.
    refuseFinish: null,
    // A link that drops once a transfer to `copy`, or of `target`, holds
    // `bytes`, set by a test and cleared as it drops.
    dropAt: null,
    // How many of the transfers it begins from now on it holds with one
    // byte that does not match what was sent, at GARBLED_AT, so that its
    // checksum differs from the file's.
    garbles: 0,
    // Samples sent since its stream last started, and every sample it sent
    // while detecting lead-off.
    sinceStart: 0, detected: 0,
    // Turns of its detection current that fail, as a check sets them: each
    // starts the block of its first judgment of a stream over, as a lost
    // sample does, which a host cannot see. And whether its stream has had
    // a judgment.
    failedTurns: 0, judged: false,
    // Whether its Device Info claims its model ready, as composed when it
    // last started, whether a weights transfer has written to the weights
    // since then, and whether an update has written to the copy it does
    // not run since then.
    ready: true, weightsWritten: false, otherWritten: false,
    // How many links it ended from its own side.
    ends: 0,
    // What its boot record says of the copy it does not run, as it found
    // that copy when it last started (protocol 1.4, section 34): 3, ran and
    // confirmed itself, until a start finds otherwise.
    otherState: 3,
    // A promise the next read of its status waits on, and one the next
    // read of its Device Info waits on, as a check sets them, each taken
    // away as that read comes.
    statusHeld: null, infoHeld: null,
  };
  const chars = new Map();
  for (const u of [P.CONTROL, P.CONTROL_RESPONSE, P.EEG_DATA, P.STATUS, P.PREDICTIONS, P.EMBEDDINGS, P.UPDATE_CONTROL, P.UPDATE_DATA])
    chars.set(u, new Char(u));
  // The device's own identity in its info, so two stand-ins are two devices,
  // its firmware's patch number, and the bias it claims when it drives one.
  // Without a working model, firmware up to 1.4.6 claims none, and 1.4.7
  // claims it, and none of what it serves, and says it has no weights
  // (protocol 1.4, section 33).
  const version = () => s.copies[s.boot.activeSlot].version;
  const from147 = () => version()[2] >= 7;
  const claimsModel = () => s.modelWorks || from147();
  const SERVED_BITS = P.CAPABILITIES.model_ready | P.CAPABILITIES.heads | P.CAPABILITIES.embeddings
    | P.CAPABILITIES.model_cadence;
  const MODEL_BITS = P.CAPABILITIES.model | SERVED_BITS;
  const capsHex = () => { const c = (bias ? 0xffed : 0xf7ed) & (!s.claimed ? ~MODEL_BITS : s.ready ? 0xffff : ~SERVED_BITS);
    return (c & 0xff).toString(16).padStart(2, '0') + (c >> 8).toString(16).padStart(2, '0'); };
  const info = () => {
    const whole = P.fromHex(ONE.slice(0, 8) + version()[2].toString(16).padStart(2, '0') + ONE.slice(10, 30)
      + capsHex() + ONE.slice(34, 38) + hw + ONE.slice(54, 56) + (hardware || '000000') + ONE.slice(62));
    return hardware === null ? whole.slice(0, P.INFO_V01_LEN) : whole;
  };
  chars.set(P.DEVICE_INFO, new Char(P.DEVICE_INFO, info()));
  const control = chars.get(P.CONTROL), response = chars.get(P.CONTROL_RESPONSE);
  const statusChar = chars.get(P.STATUS), data = chars.get(P.EEG_DATA);
  // The protocol's section 28.2: while lead-off detection is on, every gain code this
  // stand-in reports is 0, gain 1, whatever gain was asked for. The gain
  // asked for is kept in `s.gainCode` and takes effect once detection goes
  // off.
  const reportedGainCode = () => s.leadoff ? 0 : s.gainCode;
  const statusBytes = () => P.encodeStatus({ state: s.streaming ? 1 : 0, mode: s.mode, gainCode: reportedGainCode(),
    rateCode: s.rateCode, chargerState: 1, batteryPercent: s.battery.percent, loffStatp: s.loff, usbPresent: s.usb,
    droppedTotal: 0, bufferFill: 0 });
  const restate = () => { statusChar.value = new DataView(statusBytes().buffer.slice(0)); };
  restate();
  // What the device refuses while it converts, as the device does.
  const IDLE_ONLY = new Set(['set_gain', 'set_rate', 'set_mode', 'set_leadoff', 'set_pipeline',
    'clear_pipeline', 'restore_pipeline_default', 'get_converter_registers', 'remove_head', 'set_bias']);
  const ops = { writes: [], updates: [] };
  /* The status firmware 1.4.7 refuses a request with that every firmware
     before it took, or 0. Synthetic mode and lead-off detection refuse each
     other (protocol 1.4, section 32.2). The synthetic signal refuses a
     weights transfer under way, and a model such a transfer left not
     running (32.3). A device whose model does not run refuses every model
     request but GET_MODEL_INFO, and SET_EMBEDDINGS with a form other than
     off (33). */
  const MODEL_ASKS = new Set(['set_predictions', 'select_head', 'list_heads', 'list_head_encoders', 'remove_head',
    'set_model_interval', 'get_model_interval', 'set_prediction_input', 'get_prediction_input']);
  const weightsComing = () => !!s.update && s.update.target === 'weights' && s.update.state === 'receiving';
  function refusedFrom147(name, arg) {
    if (!from147()) return 0;
    const noModel = !s.modelWorks && !s.modelStopped;
    if (name === 'set_mode' && arg === 3) {
      if (s.leadoff || (weightsComing() && s.mode !== 3)) return 3;
      if (s.weightsWritten && noModel) return 2;
    }
    if (name === 'set_leadoff' && arg && s.mode === 3) return 3;
    if (name === 'start_stream' && s.mode === 3) {
      if (weightsComing()) return 3;
      if (s.weightsWritten && noModel) return 2;
    }
    if (noModel && (MODEL_ASKS.has(name) || (name === 'set_embeddings' && arg !== 0))) return 2;
    return 0;
  }
  /* What its boot information says of the copy it does not run, from
     firmware 1.4.7 (section 34): being written by an update since it
     started, with 0.0.0, and otherwise what its boot record said of that
     copy when it last started, with the version the copy holds, or 0.0.0
     where it holds no image it would start. */
  const otherCopy = () => s.otherWritten ? { otherState: 5, otherVersion: '0.0.0' }
    : { otherState: s.otherState, otherVersion: s.otherState === 0 ? '0.0.0' : s.copies[1 - s.boot.activeSlot].version.join('.') };
  // Its boot information, as it answers GET_BOOT_INFO now.
  const bootAnswer = () => P.encodeBootInfo(from147() ? { ...s.boot, ...otherCopy() } : s.boot);
  control.onWrite = b => {
    const op = b[0], name = P.NAME_BY_OPCODE.get(op), arg = b[1];
    ops.writes.push(name);
    if (s.drops.has(name)) { drop(); return; }
    if (s.silent.has(name)) return;
    let code = 0, payload = new Uint8Array(0), ends = false;
    if (s.refuses.has(name)) code = 2;
    else if (s.busy.has(name)) code = 3;
    else if (s.streaming && IDLE_ONLY.has(name)) code = 3;
    else if (refusedFrom147(name, arg)) code = refusedFrom147(name, arg);
    else switch (name) {
      // A stream starts its judgments of contact afresh, and from firmware
      // 1.4.7 the synthetic stream opens at index 1 (section 31.1).
      case 'start_stream': if (s.usb && s.mode !== 3) code = 7; else {
        s.streaming = true; s.fresh = true; s.sinceStart = 0; s.judged = false;
        if (from147() && s.mode === 3) s.index = 1;
      } break;
      case 'stop_stream': s.streaming = false; break;
      case 'reset_epoch': s.index = from147() && s.mode === 3 ? 1 : 0; break;
      case 'set_gain': s.gainCode = arg; break;
      case 'set_rate': s.rateCode = arg; break;
      case 'set_mode': s.mode = arg; break;
      case 'set_leadoff': s.leadoff = !!arg; break;
      case 'time_sync': { payload = new Uint8Array(8); new DataView(payload.buffer).setBigUint64(0, s.deviceTime, true); break; }
      case 'get_pipeline': payload = P.encodePipelineState(s.origin, s.stages); break;
      case 'get_pipeline_catalog': payload = P.encodeCatalog(P.CONTRACT_CATALOG); break;
      case 'set_pipeline': s.stages = P.decodeChain(b.slice(1)); s.origin = 1; break;
      case 'clear_pipeline': s.stages = []; s.origin = 1; break;
      case 'restore_pipeline_default': s.stages = P.defaultChain(500); s.origin = 0; break;
      case 'get_indicator': payload = new Uint8Array([s.indicator]); break;
      case 'set_indicator': s.indicator = arg; break;
      case 'get_model_interval': { payload = new Uint8Array(4); const v = new DataView(payload.buffer); v.setUint16(0, s.interval, true); v.setUint16(2, s.minimum, true); break; }
      case 'set_model_interval': s.interval = new DataView(b.buffer, b.byteOffset + 1, 2).getUint16(0, true); break;
      case 'get_name': payload = P.encodeNameParts(s.name, s.adjective); break;
      case 'set_name': { const n = P.decodeNameParts(b.slice(1)); s.name = n.name; s.adjective = n.adjective; break; }
      // Without a working model, firmware up to 1.4.6 refuses the question,
      // and 1.4.7 says it has no weights. From 1.4.7 the encoder's id reads
      // zero unless the model is ready (section 33).
      case 'get_model_info': {
        if (!s.modelWorks && !s.modelStopped && version()[2] < 7) { code = 2; break; }
        const state = s.modelStopped ? 3 : s.modelWorks ? 2 : 1;
        payload = P.encodeModelInfo({ modelState: state, activeHead: s.active,
          predictionsOn: s.predictions, encoderId: (from147() ? state === 2 : s.modelWorks) ? s.model : '0000000000000000',
          weightsVersion: [1, 0, 0], inputClasses: 1, tokensPerChannel: 0, passMs: 3000, intervalS: s.interval, generator: false }); break;
      }
      // Every slot it has, an empty one as empty.
      case 'list_heads': payload = P.encodeHeads(s.active, [0, 1, 2, 3, 4].map(k => s.heads.get(k)
        || { slot: k, state: 0, outDim: 0, headId: '0000000000000000', name: '' })); break;
      case 'list_head_encoders': payload = P.encodeHeadEncoders([...s.heads.values()].filter(h => h.slot > 0)
        .map(h => ({ slot: h.slot, encoderId: h.encoderId || P.NO_ENCODER_ID }))); break;
      case 'select_head': s.active = arg; break;
      case 'remove_head': if (arg === 0) code = 1; else { s.heads.delete(arg); if (s.active === arg) s.active = null; } break;
      case 'set_predictions': if (arg && s.active === null) code = 3; else s.predictions = !!arg; break;
      case 'set_embeddings': s.embeddings = arg; if (arg === 1) s.turnedOn++; break;
      case 'get_converter_registers': payload = P.encodeConverterRegisters({ family: 1, first: 0,
        values: P.fromHex('3c96d1e00060606060e1e1e1e10000000000000000000000') }); break;
      case 'get_battery': payload = P.encodeBattery(s.battery); break;
      case 'get_boot_info': payload = bootAnswer(); break;
      case 'clear_bonds': s.bonds++; break;
      // From firmware 1.4.7 it answers, then ends the link from its own
      // side, and refuses an argument (section 30). Before it the request
      // is one it does not know.
      case 'disconnect': if (!from147() || b.length > 1) code = 1; else { ends = true; s.ends++; } break;
      // The chain in effect for the model: the stream's, none, or its own.
      case 'get_prediction_input': payload = P.encodePredictionInput(s.input.source, s.input.source === 0 ? s.stages : s.input.stages); break;
      case 'set_prediction_input': s.input = { source: b[1], stages: P.decodeChain(b.slice(2)) }; break;
      case 'set_bias': if (!bias) code = 2; else s.bias = arg; break;
      case 'get_bias_diagnostic': if (!bias) code = 2; else payload = P.encodeBiasDiagnostic({ meanMv: 12, sdMv: 3, minMv: 5, maxMv: 20 }); break;
      default: break;
    }
    restate();
    // The answer goes once the write that carried the request has
    // returned, as the device acknowledges the write before it handles the
    // request and answers it, and a link it ends goes after its answer.
    setTimeout(() => response.notify(P.encodeResponse(op, code, payload)), 0);
    if (ends) setTimeout(drop, 0);
  };
  /* The update service, as the device behaves. A transfer is START,
     writes of at most 244 bytes, each
     checked at its first 32 bytes for an image, then FINISH. START is busy
     while it streams, resumes an identical transfer and is busy for a
     different one. FINISH before every byte has arrived fails it for good.
     A model START stops the model. ACTIVATE puts a verified file in force:
     a firmware copy is marked to start, new weights wait for the start,
     and the device restarts 200 ms after its answer. It answers a request
     once the write that carried it has returned, as a device acknowledges
     the write before it handles the request and answers it. */
  const updControl = chars.get(P.UPDATE_CONTROL);
  const VERDICT = Object.fromEntries(Object.entries(P.VERIFY_RESULTS).map(([k, v]) => [v, +k]));
  const STATE = { idle: 0, receiving: 1, complete: 2, failed: 3, aborted: 0 };
  const answer = (op, code, body) => { if (!(s.checksSilent && op === 'query')) setTimeout(() => updControl.notify(P.encodeUpdateResponse(P.UPDATE_OPS[op], code, body)), 0); };
  const modelEnds = t => {
    // A model transfer that ends with no verified FINISH: the model runs
    // again if nothing was written, and works no more if anything was.
    if (t && t.target === 'weights' && s.modelStopped) { s.modelStopped = false; if (t.written) { s.modelWorks = false; s.weightsWritten = true; } }
  };
  const envelope = t => {
    let e; try { e = P.decodeEnvelope(Uint8Array.from(t.held.slice(0, P.ENVELOPE_LEN))); } catch { return 'malformed'; }
    if (e.targetName !== t.target) return 'target';
    if (t.target === 'app' && e.slotLink !== t.copy) return 'slot';
    if (e.keyId !== 1) return 'key id';
    if (P.ENVELOPE_LEN + e.plainLen !== t.total || t.total > (t.target === 'app' ? 290816 : 401408)) return 'length';
    return null;
  };
  /* What it finds in what it decrypts, read plainly: the security counter,
     a flag for damage and one for a signature not IntoMind's, then the
     firmware's version or the model's id. */
  const verify = t => {
    const body = Uint8Array.from(t.held.slice(P.ENVELOPE_LEN));
    if (body[1] & 1) return 'hash';
    if (body[1] & 2) return 'signature';
    if (t.target === 'app') {
      if (body[0] < s.copies[s.boot.activeSlot].counter) return 'security counter';
      t.version = [body[2], body[3], body[4]]; t.counter = body[0];
    } else t.model = P.toHex(body.slice(2, 10));
    return 'verified';
  };
  // Where a transfer it garbles holds a byte that does not match what was
  // sent: past the envelope, within the first eight writes.
  const GARBLED_AT = 132;
  chars.get(P.UPDATE_DATA).onWrite = b => {
    const t = s.update;
    if (!t || t.state !== 'receiving' || t.held.length >= t.total) return;
    const before = t.held.length;
    t.held.push(...b.slice(0, t.total - before));
    if (t.garbled && before <= GARBLED_AT && GARBLED_AT < t.held.length) t.held[GARBLED_AT] ^= 0xff;
    if (t.target === 'head') return;
    if (t.target === 'app') s.otherWritten = true;
    if (before < P.ENVELOPE_LEN && t.held.length >= P.ENVELOPE_LEN) {
      const refusal = envelope(t);
      // Refused at its first 32 bytes: the transfer has failed at 32, and
      // every later write is dropped. Its checksum is taken over those 32
      // bytes from firmware 1.4.7, and over the whole write that brought the
      // 32nd byte before it (section 29.3). A model stays stopped until
      // FINISH, ABORT or a restart.
      if (refusal) {
        if (!from147()) t.crc = crc32(Uint8Array.from(t.held));
        t.held.length = P.ENVELOPE_LEN; t.state = 'failed'; t.refusal = refusal; return;
      }
    }
    const content = t.held.length - P.ENVELOPE_LEN;
    if (content > 0 && Math.floor(content / 4096) > t.flushed) { t.flushed++; if (t.target === 'weights') t.written = true; flash(); }
    const at = s.dropAt;
    if (at && t.target === at.target && (at.copy === undefined || at.copy === t.copy) && t.held.length >= at.bytes) {
      s.dropAt = null; queueMicrotask(drop);
    }
  };
  updControl.onWrite = b => {
    const r = P.decodeUpdateRequest(b);
    ops.updates.push(r.opName);
    const t = s.update;
    if (r.opName === 'start') {
      if (s.streaming) return answer('start', 3);
      const id = P.toHex(b.slice(7, 15));
      const same = t && t.state === 'receiving' && t.target === r.targetName && t.total === r.totalLen && t.id === id
        && (t.target !== 'head' || t.slot === r.slot);
      if (t && t.state === 'receiving' && !same) return answer('start', 3);
      if (!same) {
        s.update = { target: r.targetName, slot: r.slot, total: r.totalLen, id, held: [], state: 'receiving', refusal: null,
          verified: false, flushed: 0, written: false, copy: r.targetName === 'app' ? 1 - s.boot.activeSlot : r.slot,
          garbled: s.garbles > 0 };
        s.garbles = Math.max(0, s.garbles - 1);
        if (r.targetName === 'weights') s.modelStopped = true;
      }
      // From firmware 1.4.7 the largest write it takes is the smaller of
      // its own and what the link carries, and before it its own whatever
      // the link (section 29.2).
      const u = s.update, body = new Uint8Array(7), v = new DataView(body.buffer);
      body[0] = u.copy; v.setUint16(1, from147() && s.link ? Math.min(244, s.link.size - 3) : 244, true); v.setUint32(3, u.held.length, true);
      s.starts.push(u.held.length);
      return answer('start', 0, body);
    }
    if (r.opName === 'query') {
      const held = Uint8Array.from(t ? t.held : []), body = new Uint8Array(9), v = new DataView(body.buffer);
      body[0] = t ? STATE[t.state] : 0; v.setUint32(1, held.length, true); v.setUint32(5, t && t.crc !== undefined ? t.crc : crc32(held), true);
      return answer('query', 0, body);
    }
    if (r.opName === 'finish') {
      if (!t || (t.state !== 'receiving' && t.state !== 'complete')) {
        // With no transfer under way it answers no transfer, with its
        // verdict on one that failed, and a model's transfer that failed
        // ends there. From firmware 1.4.7 a transfer that failed answers
        // verification failed, with the verdict (section 29.3).
        if (t && t.state === 'failed' && t.refusal) { modelEnds(t); return answer('finish', from147() ? 6 : 4, new Uint8Array([VERDICT[t.refusal]])); }
        return answer('finish', 4);
      }
      // Asked again after it verified, it has no transfer under way: it
      // answers no transfer with the verdict it holds, verified, without
      // verifying again, and a model's transfer ends there. The transfer
      // stays verified for ACTIVATE.
      if (t.state === 'complete') { modelEnds(t); return answer('finish', 4, new Uint8Array([VERDICT.verified])); }
      // Before every byte has arrived, FINISH fails the transfer for good.
      if (t.held.length < t.total) { t.state = 'failed'; t.refusal = 'length'; modelEnds(t); return answer('finish', 6, new Uint8Array([VERDICT.length])); }
      // Refused with a status and no verdict, a model's transfer ending
      // there, as at any FINISH the firmware refuses.
      if (s.refuseFinish !== null) { modelEnds(t); if (s.refuseFinish === 4) s.update = null; return answer('finish', s.refuseFinish); }
      if (t.target === 'head') {
        const bytes = Uint8Array.from(t.held);
        let h = null;
        try { h = P.decodeHead(bytes); } catch { h = null; }
        // It keeps the transfer, with its verdict, as the firmware keeps it.
        // A head whose input is not as wide as the encoder it has loaded is
        // refused for its shape, as a device refuses one.
        if (h && h.inDim !== s.width) { t.state = 'failed'; t.refusal = 'head shape'; return answer('finish', 6, new Uint8Array([8])); }
        if (h && t.slot > 0) {
          s.heads.set(t.slot, { slot: t.slot, state: 1, outDim: h.outDim, headId: h.headId, name: h.name, encoderId: h.encoderId, bytes });
          t.state = 'complete'; t.verified = true;
          return answer('finish', 0, new Uint8Array([0]));
        }
        t.state = 'failed'; t.refusal = 'malformed';
        return answer('finish', 6, new Uint8Array([2]));
      }
      s.lastImage = Uint8Array.from(t.held);
      const verdict = verify(t);
      if (verdict !== 'verified') { t.state = 'failed'; t.refusal = verdict; modelEnds(t); return answer('finish', 6, new Uint8Array([VERDICT[verdict]])); }
      t.state = 'complete'; t.verified = true;
      if (t.target === 'weights') t.written = true;
      return answer('finish', 0, new Uint8Array([0]));
    }
    if (r.opName === 'activate') {
      // Only after a verified FINISH: with no transfer it is refused as no
      // transfer, and with one not verified as verification failed, as the
      // firmware refuses it.
      if (!t) return answer('activate', 4);
      if (!t.verified) return answer('activate', 6);
      // A head is put in force by selecting it, and ACTIVATE of one is
      // refused as unsupported, as the firmware refuses it.
      if (t.target === 'head') return answer('activate', 2);
      // Refused as a test sets, it marks nothing and does not restart. A
      // refusal for its memory comes once it has let go of the transfer, as
      // the firmware's does when it cannot write the mark.
      if (s.refuseActivate !== null) {
        if (s.refuseActivate === 5) s.update = null;
        return answer('activate', s.refuseActivate);
      }
      s.update = null;
      if (t.target === 'app') { s.marked = t.copy; s.copies[t.copy] = { version: t.version, counter: t.counter }; }
      else s.newModel = t.model;
      // An answer that cannot be sent: it does not restart, and the mark
      // stays for the next time it is switched on.
      if (s.activateAnswerUnsent) return;
      if (!s.activateAnswerLost) answer('activate', 0);
      setTimeout(() => restart('software'), TIMING.restart);
      return;
    }
    if (r.opName === 'abort') {
      // ABORT with nothing held is refused as no transfer, as the firmware
      // refuses it. Otherwise it ends the transfer, under way, failed or
      // verified, and with it a model's stop.
      if (!t) return answer('abort', 4);
      t.state = 'aborted'; modelEnds(t);
      s.update = null;
      return answer('abort', 0);
    }
    answer(r.opName, 1);
  };
  let connected = false, connects = 0;
  // Out of reach, a device does not answer a connection.
  const reach = { away: false };
  const device = new EventTarget();
  /* Every message from the host, as (kind, characteristic), every one lost,
     and the gate each passes: acted on now, kept while the device writes to
     its memory, or lost beyond the 8 it keeps. A write without a response
     completes for the host whatever becomes of it; a request lost is never
     answered, and the host's system gives up on it. */
  const heard = [], lost = [];
  // Every control request that reached it while a transfer to it was under
  // way, from its START to its end.
  const duringTransfer = [];
  let writing = false, inbox = [];
  function flash() {
    writing = true;
    setTimeout(() => { writing = false; while (inbox.length && !writing) inbox.shift()(); }, TIMING.flash);
  }
  function gate(kind, c, b, response) {
    if (!connected) return Promise.reject(Object.assign(new Error('GATT Server is disconnected.'), { name: 'NetworkError' }));
    // Restarted under a link the host still holds: nothing is answered,
    // until the link is closed and the request fails with it.
    if (deaf) return kind === 'write' && !response ? Promise.resolve() : new Promise((_, reject) => pending.add(reject));
    if (kind === 'read' && c.uuid === P.STATUS && s.statusHeld) {
      const held = s.statusHeld;
      s.statusHeld = null;
      return held.then(() => gate(kind, c, b, response));
    }
    if (kind === 'read' && c.uuid === P.DEVICE_INFO && s.infoHeld) {
      const held = s.infoHeld;
      s.infoHeld = null;
      return held.then(() => gate(kind, c, b, response));
    }
    if (kind === 'write' && s.link && b.length > s.link.size - 3) {
      if (s.link.way === 'refuses')
        return Promise.reject(Object.assign(new Error('GATT operation failed for unknown reason.'), { name: 'NotSupportedError' }));
      if (s.link.way === 'drops') return Promise.resolve();
      b = b.slice(0, s.link.size - 3);
    }
    heard.push([kind, c.uuid]);
    if (kind === 'write' && s.refusedWrites.has(c.uuid))
      return Promise.reject(Object.assign(new Error('GATT operation failed for unknown reason.'), { name: 'NotSupportedError' }));
    if (s.update && s.update.state === 'receiving' && kind === 'write' && c.uuid === P.CONTROL)
      duringTransfer.push(P.NAME_BY_OPCODE.get(b[0]));
    if (kind === 'write' && c.uuid === P.UPDATE_CONTROL && s.loses.has(P.decodeUpdateRequest(b).opName)) {
      lost.push([kind, c.uuid, P.decodeUpdateRequest(b).opName]);
      return new Promise((_, reject) => setTimeout(() => reject(new Error('the system gave up on a request the device never answered')), TIMING.givesUp));
    }
    const link = connects;
    const act = (resolve, reject) => () => {
      if (link !== connects || !connected) return reject(new Error('GATT Server is disconnected.'));
      if (kind === 'read') return resolve(c.value);
      if (kind === 'notify') { c.notifying = true; return resolve(c); }
      if (c.uuid === P.UPDATE_DATA && response) return reject(new Error('the device refused a write with a response to Update Data'));
      if (c.onWrite) c.onWrite(c.uuid === P.UPDATE_DATA ? b.slice(0, 244) : b);
      resolve();
    };
    if (kind === 'write' && !response) {
      const go = act(() => {}, () => {});
      if (!writing) go(); else if (inbox.length < 8) inbox.push(go); else lost.push([kind, c.uuid]);
      return Promise.resolve();
    }
    return new Promise((resolve, reject) => {
      const go = act(v => { pending.delete(reject); resolve(v); }, e => { pending.delete(reject); reject(e); });
      if (!writing) return go();
      pending.add(reject);
      if (inbox.length < 8) return inbox.push(go);
      lost.push([kind, c.uuid]);
      setTimeout(() => { pending.delete(reject); reject(new Error('the system gave up on a request the device never answered')); }, TIMING.givesUp);
    });
  }
  // Every request not answered when the link drops fails with it.
  const pending = new Set();
  for (const c of chars.values()) c.gate = gate;
  /* It restarts: the link drops, it is away a while, and it starts: a
     marked copy on trial, a copy on trial for its next start, or after a
     trial's second start with no host connected the other copy, with the
     reason. A restart ends any transfer, checks the model, and selects the
     built-in head. */
  let deaf = false;
  function drop() {
    if (!connected) return;
    connected = false; deaf = false; inbox = [];
    for (const reject of [...pending]) reject(Object.assign(new Error('GATT Server is disconnected.'), { name: 'NetworkError' }));
    pending.clear();
    device.dispatchEvent(new Event('gattserverdisconnected'));
  }
  function restart(why) {
    if (s.dropUnseen && connected) deaf = true; else drop();
    s.streaming = false; s.on = false;
    setTimeout(() => start(why), TIMING.away);
  }
  function start(why) {
    s.on = true;
    for (const [kind, names] of Object.entries(s.fromStart)) for (const n of names) s[kind].add(n);
    const boot = s.boot;
    let { activeSlot, bootReason, slotState } = boot;
    const hardware = { 'power on': 0, software: 2, watchdog: 3 }[why] ?? 0;
    // What its boot record says of the copy it does not run, as it finds
    // it now: the copy it left for a marked one, which ran and confirmed
    // itself, or was still on trial; a copy it gave up on its trial,
    // refused; a copy an update wrote to and that it did not start, no
    // image it would start; and otherwise as it was.
    if (s.marked !== null && !s.ignoresMark) { s.otherState = slotState === 1 ? 3 : 2; activeSlot = s.marked; s.marked = null; slotState = 0; bootReason = 5; s.trialStarts = 1; }
    else if (slotState === 0) {
      s.trialStarts++;
      if (s.trialStarts > 2) { activeSlot = 1 - activeSlot; slotState = 1; bootReason = 6; s.trialStarts = 0; s.otherState = 4; }
      else bootReason = hardware;
    } else { s.marked = null; bootReason = hardware; }
    if (s.otherWritten && bootReason !== 5 && bootReason !== 6) s.otherState = 0;
    s.boot = { activeSlot, bootReason, slotState, bootCount: boot.bootCount + 1 };
    const t = s.update; s.update = null;
    if (t && t.state !== 'complete') modelEnds(t);
    if (s.modelStopped) { s.modelStopped = false; if (t && t.written) s.modelWorks = false; }
    if (s.newModel) { s.model = s.newModel; s.modelWorks = true; s.newModel = null; }
    s.streaming = false; s.active = 0; s.predictions = false; s.embeddings = 0;
    s.claimed = claimsModel(); s.ready = s.modelWorks; s.weightsWritten = false; s.otherWritten = false;
    chars.get(P.DEVICE_INFO).value = new DataView(info().buffer.slice(0));
    // A new copy that fails at every start restarts before any host can
    // connect, until the device gives it up.
    if (s.newCopyCrashes && slotState === 0) { s.on = false; setTimeout(() => restart('watchdog'), 10); }
  }
  const server = {
    get connected() { return connected; },
    connect() {
      if (s.refuseConnections) return Promise.reject(Object.assign(new Error('the system refused the connection'), { name: 'NotAllowedError' }));
      if (reach.away || !s.on) return new Promise((_, reject) => setTimeout(() => reject(new Error('out of reach')), 20));
      connected = true; s.connects++; connects++;
      // A copy on trial confirms itself the moment a host connects, unless
      // its confirmation fails, when it stays on trial and tries again.
      if (s.boot.slotState === 0 && !s.confirmFails) { s.boot = { ...s.boot, slotState: 1 }; s.trialStarts = 0; }
      return Promise.resolve(server);
    },
    disconnect() { if (deaf) { connected = true; deaf = false; } drop(); },
    // The service, and each characteristic of it, new objects on each connection.
    getPrimaryService() {
      const link = connects, up = () => connected && connects === link, made = new Map();
      return Promise.resolve({ getCharacteristic: u => {
        if (!chars.has(u)) return Promise.reject(new Error('no ' + u));
        if (!made.has(u)) made.set(u, new Seen(chars.get(u), up));
        return Promise.resolve(made.get(u));
      } });
    },
  };
  Object.assign(device, { id, name, gatt: server });
  // Eighteen samples a packet, every 36 ms, while the device streams.
  // The device says how it is every tenth of these, as a device's status does.
  // Detecting lead-off from firmware 1.4.6, it judges each electrode over
  // 0.512 s of samples, and every bit reads 0 until its first judgment of a
  // stream, 0.512 s in or later, latched with a packet's last sample. It
  // starts that first block over when it has to, for a reason of its own.
  // From firmware 1.4.7 the bits hold its judgment from the first to the
  // stream's end, and each packet says whether they are one in data flag
  // bit 5 (section 28.3).
  // Plugged in, it ends the natural signal's stream with the packet that
  // says USB power appeared, as a device does, and refuses to start again
  // until the cable is out.
  let beat = 0;
  const feeder = setInterval(() => {
    if (connected && ++beat % 10 === 0) chars.get(P.STATUS).notify(statusBytes());
    if (!s.streaming || !connected) return;
    const rows = Array.from({ length: 18 }, (_, r) => [1000 + r, -2000 + r, 3000 - r, 400]);
    let judging = version()[2] >= 6 && s.sinceStart + rows.length - 1 < Math.round(0.512 * P.RATE_BY_CODE[s.rateCode]);
    if (s.leadoff && !judging && !s.judged && s.failedTurns > 0) { s.failedTurns--; s.sinceStart = 0; judging = true; }
    const judged = s.leadoff && (!judging || (from147() && s.judged));
    if (judged) s.judged = true;
    data.notify(P.encodePacket({ index: s.index, deviceTime: s.deviceTime, gainCode: reportedGainCode(), rateCode: s.rateCode,
      counts: rows, discontinuity: s.fresh, leadoffActive: s.leadoff, mode: s.mode, loffStatp: judged ? s.loff : 0, usbPresent: s.usb,
      leadoffJudged: from147() && judged }));
    if (s.leadoff) s.detected += rows.length;
    s.fresh = false; s.index += 18; s.deviceTime += 36000n; s.sinceStart += rows.length;
    if (s.usb && s.mode !== 3) { s.streaming = false; restate(); }
    if (s.embeddings === 1) {
      // Ninety-six values, as the device's info says, around one pattern or
      // its opposite as the embeddings were turned on an odd or even time.
      const sign = s.turnedOn % 2 ? 1 : -1;
      const values = Array.from({ length: 96 }, (_, i) => {
        s.seed = (s.seed * 48271) % 2147483647;
        return sign * (i % 2 ? -30 : 30) + (s.seed % 13) - 6;
      });
      s.sent.set(s.index, values);
      const base = { index: s.index, deviceTime: s.deviceTime, windowSamples: 2000, encoderId: ENCODER, embedDim: 96 };
      chars.get(P.EMBEDDINGS).notify(P.encodeEmbedding({ ...base, first: 0, moreParts: true, values: values.slice(0, 64) }));
      chars.get(P.EMBEDDINGS).notify(P.encodeEmbedding({ ...base, first: 64, values: values.slice(64) }));
    }
  }, 36);
  /* It holds the first `n` bytes of `file`, of `target`, as a transfer
     still under way, as a transfer that broke leaves it. With `wrong`, the
     `n` bytes it holds do not match the file: a write of 244 bytes in the
     middle is missing and the bytes after it are held in its place, as an
     older sender that lost a piece leaves them. A model's transfer stops
     the model, as its START does. */
  function hold(target, file, n, wrong = false) {
    const half = Math.floor(n / 2);
    const held = wrong ? [...file.slice(0, half), ...file.slice(half + 244, n + 244)] : [...file.slice(0, n)];
    const content = Math.max(0, n - P.ENVELOPE_LEN);
    s.update = { target, slot: 0, total: file.length, id: P.toHex(sha256(file).subarray(0, 8)), held, state: 'receiving',
      refusal: null, verified: false, flushed: Math.floor(content / 4096), written: target === 'weights' && content >= 4096,
      copy: target === 'app' ? 1 - s.boot.activeSlot : 0, garbled: false };
    if (target === 'weights') s.modelStopped = true; else s.otherWritten = true;
  }
  return { s, device, server, ops, feeder, reach, heard, lost, duringTransfer, drop, restart, start, hold, bootAnswer,
    switchOffAndOn() { restart('power on'); },
    // Whether every characteristic the page subscribed to is bound to an
    // object of the connection the device has now, so the page hears it.
    heardNow() {
      return [...chars.values()].filter(c => c.bound).every(c => c.bound.up());
    } };
}

/* ------------------------------------------------- the browser around it */
class FileH {
  constructor(name) { this.kind = 'file'; this.name = name; this.bytes = new Uint8Array(); this.modified = 0; }
  async getFile() { const b = this.bytes; return { lastModified: this.modified, size: b.length, arrayBuffer: async () => b.slice().buffer }; }
  async createWritable() {
    const chunks = [], h = this;
    return { write: async d => { chunks.push(new Uint8Array(d)); },
      close: async () => { const out = new Uint8Array(chunks.reduce((a, c) => a + c.length, 0)); let o = 0;
        for (const c of chunks) { out.set(c, o); o += c.length; } h.bytes = out; h.modified = ++FileH.clock; } };
  }
}
FileH.clock = 1;
class DirH {
  constructor() { this.kind = 'directory'; this.items = new Map(); }
  async getDirectoryHandle(n, o = {}) { if (!this.items.has(n)) { if (!o.create) throw Object.assign(new Error(n), { name: 'NotFoundError' }); this.items.set(n, new DirH()); } return this.items.get(n); }
  async getFileHandle(n, o = {}) { if (!this.items.has(n)) { if (!o.create) throw Object.assign(new Error(n), { name: 'NotFoundError' }); this.items.set(n, new FileH(n)); } return this.items.get(n); }
  async *entries() { for (const e of [...this.items]) yield e; }
  async removeEntry(n) { this.items.delete(n); }
}
class Locks {
  constructor() { this.held = new Map(); }
  request(name, opts, cb) {
    if (typeof opts === 'function') { cb = opts; opts = {}; }
    const prev = this.held.get(name);
    if (opts.ifAvailable && prev) return Promise.resolve().then(() => cb(null));
    if (opts.ifAvailable) return Promise.resolve().then(() => cb({ name }));
    return new Promise((resolve, reject) => {
      const entry = { reject };
      if (prev && opts.steal) prev.reject(Object.assign(new Error('stolen'), { name: 'AbortError' }));
      this.held.set(name, entry);
      Promise.resolve(cb()).then(v => { if (this.held.get(name) === entry) this.held.delete(name); resolve(v); });
    });
  }
}

const root = new DirH(), locks = new Locks(), timers = [], blobs = new Map(), downloads = [];
let owned = 0;
/* The update site's files, by their path on the site the page is given,
   and every address the link fetched. */
const releaseFiles = new Map(), updatesFetched = [];
const env = {
  locks, storageRoot: async () => root, persist: async () => true,
  setTimeout: (f, ms) => setTimeout(f, ms), clearTimeout: t => clearTimeout(t),
  setInterval: (f, ms) => { const t = setInterval(f, ms); timers.push(t); return t; }, clearInterval: t => clearInterval(t),
  now: () => performance.now(), date: () => new Date(2026, 0, 1, 12, 0, 0),
  blobUrl: (bytes) => { const u = `blob:test/${blobs.size}`; blobs.set(u, bytes); return u; },
  download: (name, bytes) => downloads.push({ name, bytes }),
  // A person's own file as a module: in a browser a URL of its bytes, here a file of them.
  moduleUrl: text => { const p = join(scratch, `own-${++owned}.mjs`); writeFileSync(p, text); return pathToFileURL(p).href; },
  revokeUrl: () => {},
  // No update address, as the page ships, until a check sets one.
  updateSource: '',
  fetchUpdate: async url => {
    updatesFetched.push(url);
    const bytes = releaseFiles.get(url.replace(/^https:\/\/updates\.example\/release\//, ''));
    if (!bytes) throw new Error(`the update source answered 404 for ${url}`);
    return bytes.slice();
  },
};
/* An image as IntoMind wraps one: its plain envelope, then what a device
   decrypts, which for the stand-in starts with the image's security counter. */
function image(target, slot, counter, n = 40000) {
  const out = new Uint8Array(P.ENVELOPE_LEN + n);
  out.set(P.encodeEnvelope({ target, slotLink: target === 'app' ? slot : 0xff, keyId: 1, nonce: new Uint8Array(16).fill(7), plainLen: n }));
  out[P.ENVELOPE_LEN] = counter;
  for (let i = P.ENVELOPE_LEN + 1; i < out.length; i++) out[i] = (i * 7) & 0xff;
  return out;
}
const dev = standIn();
// What the browser's chooser hands back next: the first device, then whichever a check sets.
let offered = null;
let asked = 0;
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { bluetooth: {
  requestDevice(options) { asked++; globalThis.lastRequest = options; return Promise.resolve(offered || dev.device); },
} } });

const messages = [];
const link = makeBrowserLink(pkg, env);
link.listen(m => messages.push(m));
const status = () => [...messages].reverse().find(m => m.type === 'status');
/* One device's entry in the last status, as the program lists each in `linked`. */
const linkedOf = id => ((status() || {}).linked || []).find(x => x.device === id);
const after = (from, type) => messages.slice(from).filter(m => m.type === type);
const call = async (path, body) => {
  const r = await link.fetch(path, body === undefined ? {} : { method: 'POST', body: JSON.stringify(body) });
  return { ok: r.ok, status: r.status, body: r.ok ? await r.json() : await r.text() };
};
/* What the page's update panel says of a status this link sent, from the
   page's own renderer, as the program's tests read the program's. */
function updatePanel(st) {
  const file = join(scratch, 'panel.json');
  writeFileSync(file, JSON.stringify({ scenario: 'operations', statuses: [st], routes: {}, press: [] }));
  return JSON.parse(execFileSync(process.execPath, [join(HERE, 'page_render.js'), file], { encoding: 'utf8' })).update;
}
/* The settings' Apply, pressed in the page's own renderer, at Advanced, on
   a status this link sent, with the boxes a person changed, by value: the
   boxes as drawn and changed, each body the page sent, and what it said. */
function applyPress(st, picks) {
  const file = join(scratch, 'apply.json');
  writeFileSync(file, JSON.stringify({ scenario: 'operations', tier: 'advanced', statuses: [st], routes: {},
    press: ['apply:' + JSON.stringify(picks)] }));
  return JSON.parse(execFileSync(process.execPath, [join(HERE, 'page_render.js'), file], { encoding: 'utf8' })).apply;
}

/* For tests/test_training.py: each training file in the list TRAIN_FROM names,
   trained here, and what the link answered, so the program's answers to the
   same files can be held to these. */
if (process.env.TRAIN_FROM) {
  const out = [];
  for (const training of JSON.parse(readFileSync(process.env.TRAIN_FROM, 'utf8'))) {
    const r = await call('/api/heads/train', { training });
    out.push({ status: r.status, body: r.body });
  }
  writeFileSync(process.env.TRAIN_FROM + '.out', JSON.stringify(out));
  for (const t of timers) clearInterval(t);
  clearInterval(dev.feeder);
  rmSync(scratch, { recursive: true, force: true });
  process.exit(0);
}

/* For tests/test_hub.py: the status this link gives of the stand-in once it
   streams, and its answers to what the page reads for BCI settings, in the
   file LEVELS_TO names, so what each level shows can be held to the same
   list with this link as with the program. */
if (process.env.LEVELS_TO) {
  await link.choose();
  await until('the live view starts', () => status() && status().live);
  await until('a status report gives the battery', () => linkedOf('stand-in-1').battery_percent != null);
  const routes = {};
  for (const path of ['/api/model', '/api/prediction_input', '/api/battery', '/api/boot_info', '/api/pipeline_catalog'])
    routes[path] = (await call(path)).body;
  writeFileSync(process.env.LEVELS_TO, JSON.stringify({ status: status(), routes }));
  for (const t of timers) clearInterval(t);
  clearInterval(dev.feeder);
  rmSync(scratch, { recursive: true, force: true });
  process.exit(0);
}

/* Every refusal in tests/refusals.json reads the same through this link as
   through the program, which tests/test_hub.py holds to the same file: the
   library's sentence with no exception's name before it, and every name from
   code in words. The package writes the name before its words, and the page
   names its own refusals by their kind. Where the package words a refusal
   in its own spelling, the case holds that too, in `package`, and it reads
   as the same sentence. */
{
  const cases = JSON.parse(readFileSync(join(HERE, 'refusals.json'), 'utf8'));
  const wrong = [];
  for (const c of cases) {
    const asPackage = link.said(new Error(c.text ? `${c.kind}: ${c.text}` : ''));
    const asPage = c.kind === 'KeyError' ? asPackage : link.said(Object.assign(new Error(c.text), { name: c.kind }));
    const bare = c.text ? asPackage : link.said(Object.assign(new Error(''), { name: c.kind }));
    if (bare !== c.words || asPage !== c.words) wrong.push(`${c.text} -> ${bare} | ${asPage}`);
    if (c.package !== undefined) {
      const spelled = link.said(new Error(`${c.kind}: ${c.package}`));
      if (spelled !== c.words) wrong.push(`${c.package} -> ${spelled}`);
    }
  }
  check('a refusal reads as the library\'s sentence in words, with no exception\'s name, as the program reads it',
    cases.length >= 15 && wrong.length === 0, wrong.join(' || '));
}

/* Every name the package gives a method or a function: each class's
   methods, and each module's functions. */
function packageMethods() {
  const names = new Set(), seen = new Set();
  const walk = (v, depth) => {
    if (v === null || (typeof v !== 'object' && typeof v !== 'function') || seen.has(v)) return;
    seen.add(v);
    if (typeof v === 'function') {
      for (let o = v.prototype; o && o !== Object.prototype; o = Object.getPrototypeOf(o))
        for (const k of Object.getOwnPropertyNames(o))
          if (k !== 'constructor' && typeof Object.getOwnPropertyDescriptor(o, k).value === 'function') names.add(k);
      return;
    }
    if (depth > 1) return;
    for (const k of Object.keys(v)) { if (typeof v[k] === 'function') names.add(k); walk(v[k], depth + 1); }
  };
  walk(pkg, 0);
  return names;
}
/* The plain objects the page builds itself, whose fields happen to share a
   name with one of the package's functions: a run's request, the settings
   applied, the model's answer, a device as the page holds it, made by its
   own `fresh`, whose `update` is the update it runs and shares its name
   with the running checksum's own method. */
const PAGE_OWN = new Set(['body', 'applied', 'out', 'd']);
/* A method an object carries of its own in place of its class's. */
const ownMethods = o => Object.getOwnPropertyNames(o).filter(k => k in Object.getPrototypeOf(o)
  && typeof Object.getOwnPropertyDescriptor(o, k).value === 'function');

try {
  /* Nothing anywhere in the page replaces a package method or wraps one:
     nothing is assigned to, or deleted from, a name the package gives a
     method or a function, and no prototype or property is redefined. */
  const METHODS = packageMethods();
  const script = PAGE.slice(PAGE.indexOf('<script>'), PAGE.lastIndexOf('</script>'));
  const replaced = [];
  for (const m of script.matchAll(/([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\.([A-Za-z_$][\w$]*)\s*(?:\*\*|<<|>>>?|&&|\|\||\?\?|[-+*\/%&|^])?=(?!=)/g))
    if (METHODS.has(m[2]) && !PAGE_OWN.has(m[1])) replaced.push(m[0]);
  for (const m of script.matchAll(/\bdelete\s+[\w$.]+\.([A-Za-z_$][\w$]*)/g)) if (METHODS.has(m[1])) replaced.push(m[0]);
  for (const m of script.matchAll(/\.prototype\b|Object\.(?:defineProperty|defineProperties|setPrototypeOf)|Reflect\.(?:set|defineProperty)\b/g)) replaced.push(m[0]);
  check('nothing in the page replaces or wraps a package method', METHODS.size > 200 && METHODS.has('saveRecording') && replaced.length === 0,
    `${METHODS.size} names; ${replaced.join(' | ')}`);

  /* What the page reads before anything is connected. */
  const first = status();
  check('a page with nothing connected says so and offers Connect', first && !first.connected && first.link_action === 'Connect');
  const HUB_STATUS = ['type', 'connected', 'connecting', 'scanning', 'devices', 'another_listener', 'link_action',
    'device', 'fw', 'running', 'live', 'state', 'actual', 'caps', 'contact_detection', 'prediction', 'embeddings', 'config_err',
    'linked', 'runs', 'loaded', 'load_errors'];
  check('the status carries every field the program sends', HUB_STATUS.every(k => k in first), HUB_STATUS.filter(k => !(k in first)).join(', '));
  check('the status carries no top-level unit or run, and nothing loaded from a file',
    !('unit' in first) && !('run' in first) && first.linked.length === 0 && first.runs.length === 0
    && first.loaded.length === 0 && first.load_errors.length === 0);
  const exps = (await call('/api/experiments')).body, anas = (await call('/api/analyses')).body, fmts = (await call('/api/formats')).body;
  check('the experiments are the library\'s, head training among them', exps.length === pkg.experiments.REGISTRY.size
    && exps.map(e => e.name).join() === [...pkg.experiments.REGISTRY.keys()].join() && exps.some(e => e.name === 'head_training'), exps.map(e => e.name).join(','));
  check('the analyses are the library\'s seven, none taking several recordings together',
    anas.length === 7 && anas.every(a => 'needs_events' in a && a.several === false), anas.map(a => a.name).join(','));
  check('the formats are the six with their suffixes', fmts.map(f => f.name + f.suffix).join(' ') === 'npz.npz edf.edf bdf.bdf csv.csv tsv.tsv mat.mat');
  check('no recordings yet', (await call('/api/captures')).body.length === 0);

  /* Connect: the browser's chooser, then the device brought to a known state. */
  await link.choose();
  check('the chooser asks for devices that offer the service', asked === 1 && globalThis.lastRequest.filters[0].services[0] === P.SERVICE);
  await until('the live view starts', () => status().live);
  const on = status();
  check('connected, streaming, and Disconnect offered', on.connected && on.state === 'streaming' && on.link_action === 'Disconnect');
  check('the status lists the device in linked, by the browser\'s id for it, with its own state',
    on.linked.length === 1 && on.linked[0].device === 'stand-in-1' && on.linked[0].name === "Ada's Blue IntoMind One"
    && on.linked[0].connected && on.linked[0].live && on.linked[0].run === null && on.linked[0].running === null
    && ['actual', 'caps', 'contact_detection', 'prediction', 'embeddings', 'update', 'config_err', 'link_action', 'fw', 'state', 'why'].every(k => k in on.linked[0]),
    JSON.stringify(on.linked).slice(0, 200));
  /* The battery level the device's own status reports carry, the latest
     one heard, is in its entry, as the program gives it, and the page shows
     it between the device's light and its name: nothing is asked of the
     device for it. A new report changes it, and a device that reports none
     has none. */
  {
    await until('a status report gives the battery', () => linkedOf('stand-in-1').battery_percent === 61);
    const reads = () => dev.heard.filter(([k, u]) => k === 'read' && u === P.STATUS).length, read0 = reads();
    const page = st => {
      const file = join(scratch, 'units.json');
      const routes = { '/api/experiments': [{ name: 'baseline', doc: 'd', params: [], enforced: {}, prereg: {} }], '/api/run': { ok: true, run: 'r1' } };
      writeFileSync(file, JSON.stringify({ scenario: 'units', link: 'browser', routes, statuses: [st], experiment: 'baseline' }));
      return JSON.parse(execFileSync(process.execPath, [join(HERE, 'page_render.js'), file], { encoding: 'utf8' }));
    };
    const shown = page(status());
    check('the page shows the battery a status report gave, between the light and the name',
      shown.led_battery && shown.led_battery.text === '61%' && shown.led_battery.label === 'battery 61%', JSON.stringify(shown.led_battery));
    dev.s.battery = { ...dev.s.battery, percent: 58 };
    await until('a new status report changes the battery', () => linkedOf('stand-in-1').battery_percent === 58);
    dev.s.battery = { ...dev.s.battery, percent: null };
    await until('a status report with no battery takes it away', () => linkedOf('stand-in-1').battery_percent === null);
    const none = page(status());
    dev.s.battery = { ...dev.s.battery, percent: 61 };
    await until('the battery is back', () => linkedOf('stand-in-1').battery_percent === 61);
    check('a new status report changes the battery, one with none takes it away, the page then shows none, and the status was never read for it',
      reads() === read0 && none.led_battery === null && none.led === "Ada's Blue IntoMind One streaming", JSON.stringify([reads(), read0, none.led_battery, none.led]));
  }
  const w = dev.ops.writes;
  const at = n => w.indexOf(n);
  check('whatever was running stops, lead-off comes off and embeddings stop, before anything else, and predictions stay as the device has them',
    at('stop_stream') === 0 && at('set_leadoff') === 1 && at('set_embeddings') === 2 && at('set_predictions') === -1, w.slice(0, 5).join(','));
  check('the clock is calibrated with five exchanges', w.filter(n => n === 'time_sync').length === 5);
  check('the stream starts as the library starts it', at('set_samples_per_packet') > at('time_sync') && w.lastIndexOf('start_stream') === w.length - 1);
  check('the controls are the device\'s own profile, marked settable where the page can apply them',
    on.caps.controls.gain.settable === true && on.caps.controls.gain.options.includes(24) && on.caps.controls.embeddings.settable === false);
  check('the configuration is what the device reports', on.actual.gain === 24 && on.actual.rate === 500 && on.actual.indicator === 'reserved'
    && on.actual.composed_name === "Ada's Blue IntoMind One" && on.actual.mains === 'both', JSON.stringify(on.actual));
  check('lead-off detection reads unknown until this page sets it', on.contact_detection === 'unknown');
  check('the link is the browser\'s own transport', on.caps.transport === 'bluetooth-le' && on.fw === '1.4.6');

  /* Samples reach the trace in microvolts. */
  const m0 = messages.length;
  await until('samples reach the trace', () => after(m0, 'data').length > 0);
  const d = after(m0, 'data')[0];
  check('a data message names its device and carries every channel, its offset, and the rate from the wire',
    d.device === 'stand-in-1' && !('unit' in d)
    && ['ch1', 'ch2', 'ch3', 'ch4'].every(k => Array.isArray(d[k]) && d[k].length) && d.dc.length === 4 && d.rate === 500 && d.gain === 24);
  check('contact is unknown while detection is off', d.contact.every(c => c === null));

  /* A setting: the stream pauses for it, the device is read back. */
  const before = dev.ops.writes.length;
  const g = await call('/api/config', { gain: 12 });
  check('a gain change is applied and read back', g.ok && g.body.applied.gain === 12 && g.body.status.actual.gain === 12, JSON.stringify(g.body).slice(0, 200));
  const cw = dev.ops.writes.slice(before);
  check('the stream stops for it, starts again, and the device is read back',
    cw[0] === 'stop_stream' && cw.indexOf('start_stream') > cw.indexOf('set_gain') && cw.lastIndexOf('get_name') > cw.indexOf('start_stream'), cw.join(','));
  const bad = await call('/api/config', { embeddings: 'window' });
  check('a control the page cannot apply is refused by name', !bad.ok && bad.status === 409 && bad.body.startsWith('this application cannot set embeddings. It can set the adjective, the bias, the gain, the light, contact detection,'), bad.body);
  const loudSource = await call('/api/config', { signal_source: 'loud' });
  check('a signal source the device does not have is refused in words, as the program refuses it', loudSource.status === 409
    && loudSource.body === 'the signal source is the electrodes, the test signal, shorted inputs or the synthetic signal, not "loud"',
    loudSource.body);
  const noBias = await call('/api/config', { bias: 'on' });
  check('the bias is refused on a device that drives no bias electrode, in the library\'s words, and nothing is sent',
    !noBias.ok && noBias.status === 409 && noBias.body === 'this device does not drive a bias electrode: it does not claim the bias electrode capability'
    && !dev.ops.writes.includes('set_bias'), noBias.body);
  const mains = await call('/api/config', { mains: '60' });
  check('the mains region is set and read back from the chain', mains.ok && mains.body.status.actual.mains === '60', JSON.stringify(mains.body).slice(0, 160));
  const nm = await call('/api/config', { name: 'Bea', adjective: 'Green' });
  check('the name is set and read back', nm.ok && nm.body.status.actual.composed_name === "Bea's Green IntoMind One");

  /* Electrode contact, on demand. */
  dev.s.loff = 0b0010;
  const heardBefore = messages.length, detectedBefore = dev.s.detected;
  const c = await call('/api/contact_check', {});
  const detectedDuring = dev.s.detected - detectedBefore;
  check('contact is checked with the current on for the check alone', c.ok && c.body.ok && c.body.channels.join() === 'true,false,true,true' && dev.s.leadoff === false, JSON.stringify(c.body));
  const saidDuring = messages.slice(heardBefore).filter(m => m.type === 'status').map(m => m.linked[0].contact_detection);
  check('the page is told detection is on as the check starts and off as it ends, so it can say the signal may be distorted',
    saidDuring.indexOf('on') >= 0 && saidDuring.lastIndexOf('off') > saidDuring.indexOf('on') && saidDuring[saidDuring.length - 1] !== 'on', saidDuring.join());
  // Firmware 1.4.6 judges each electrode over 0.512 s of samples, 256 at
  // 500 a second, and every bit reads 0 until the device's first judgment,
  // 0.512 s in or later. Each packet carries the bits of its last sample,
  // so the package marks not judged the samples of every packet before the
  // one that carries the first judgment, 14 packets of 18 here, 252
  // samples: the check reads every sample after them, short only of the
  // last packets sent as it ended.
  check('the verdict reads what the check collected that the package marks judged, every reading after the device\'s first judgment, not what the live view last left',
    c.ok && c.body.n >= 900 && detectedDuring - c.body.n >= 252 && detectedDuring - c.body.n < 252 + 200,
    JSON.stringify([c.body, detectedDuring]));
  dev.s.loff = 0;
  await until('the live view is back after the check', () => dev.s.streaming && status().live);

  /* The protocol's section 28.2: while lead-off detection is on, the device samples at
     gain 1 and Status says so, whatever gain was asked for. A gain asked
     for meanwhile is accepted and takes effect once detection goes off. */
  const gainWhileChecking = await call('/api/config', { leadoff: true });
  check('contact detection is on', gainWhileChecking.ok && gainWhileChecking.body.status.actual.leadoff === true);
  const gainDuring = await call('/api/config', { gain: 6 });
  check('a gain asked for while detection is on is accepted, not refused for a mismatch it does not report yet',
    gainDuring.ok && gainDuring.body.applied.gain === 6, JSON.stringify(gainDuring.body));
  const gainAfter = await call('/api/config', { leadoff: false });
  check('the gain in force while detection was on is read back now it is off',
    gainAfter.ok && gainAfter.body.status.actual.gain === 6, JSON.stringify(gainAfter.body));
  await call('/api/config', { gain: 12 });     // back to what later checks expect

  /* The model. */
  const mdl = (await call('/api/model')).body;
  const held = mdl.heads.filter(h => h.state !== 'empty');
  check('the model and every slot, each head with the encoder it names', mdl.supported && mdl.state === 'ready' && mdl.heads.length === 5
    && held.length === 2 && held[1].trained_beside_this_encoder === true && held[0].trained_beside_this_encoder === null && mdl.slots === 4,
    JSON.stringify(mdl).slice(0, 200));
  const pr = await call('/api/predictions', { on: true });
  check('predictions turn on', pr.ok && pr.body.predictions_on === true);
  /* The stand-in sends no prediction of its own, so one is sent as a device sends one. */
  const p0 = messages.length;
  (await (await dev.server.getPrimaryService()).getCharacteristic(P.PREDICTIONS)).notify(P.encodePrediction({
    index: 1, deviceTime: 1000n, headSlot: 1, headId: '1112131415161718', outputs: [0.25, 0.5, 0.25],
    windowSamples: 2000, gapInWindow: false, leadoffInWindow: false, dutyReduced: false, inputSource: 0 }));
  await until('the prediction reaches the page', () => after(p0, 'prediction').length > 0, 3000);
  const pm = after(p0, 'prediction')[0];
  check('a prediction message names its device', pm && pm.device === 'stand-in-1' && !('unit' in pm) && pm.head_slot === 1, JSON.stringify(pm));
  await call('/api/predictions', { on: false });
  const regs = await call('/api/registers');
  check('the converter\'s registers are read with the stream paused around the read', regs.ok && regs.body.family === P.CONVERTER_FAMILIES[1] && dev.s.streaming, regs.body.family || regs.body);
  /* Embeddings, collected from the device's stream to a file kept here and downloaded. */
  const e0 = downloads.length;
  const emb = await call('/api/embeddings', { windows: 2, form: 'window' });
  check('a collection starts', emb.ok && emb.body.running === true && emb.body.target === 2, JSON.stringify(emb.body));
  await until('the collection finishes', () => status().embeddings && !status().embeddings.running, 10000);
  const job = status().embeddings, file = downloads[e0];
  check('it gathers whole windows and writes them to a file', job.got === 2 && job.error === null && /^embeddings-.*\.json$/.test(job.file), JSON.stringify(job));
  const written = file && JSON.parse(new TextDecoder().decode(file.bytes));
  check('the file holds each window\'s embedding, as the program writes it',
    written && written.windows.length === 2 && written.windows.every(w => w.embedding.length === 96 && w.embedding.join() === (dev.s.sent.get(w.index) || []).join())
    && written.encoder_id === ENCODER && written.embed_scale === 4096, file ? JSON.stringify(written).slice(0, 160) : 'nothing downloaded');
  check('embeddings are off again on the device', dev.s.embeddings === 0);
  const id = await call('/api/identify', { seconds: 5 });
  check('identify blinks the light', id.ok && id.body.seconds === 5);

  /* Every operation the device declares, each about the device, from its
     own answer, and one it does not declare refused before anything is
     sent, in the library's words. */
  const claimed = status().linked[0].caps;
  check('the status lists every capability the device claims, by the protocol\'s name, and no bias on a device that drives none',
    claimed.claims.join() === 'battery_voltage,leadoff,test_signal,input_short,update,model,model_ready,heads,pipeline,'
      + 'embeddings,indicator,converter_registers,model_cadence,synthetic,device_name' && !('bias' in claimed.controls), claimed.claims.join());
  check('the status lists the device panel\'s operations the device answers, as the program lists them',
    JSON.stringify(claimed.operations) === '["boot_info","clear_bonds"]', JSON.stringify(claimed.operations));
  const bat = await call('/api/battery');
  check('the battery is read from the device, in its words', bat.ok
    && JSON.stringify(bat.body) === JSON.stringify({ millivolts: 3920, percent: 61, charger: 'charging' }), JSON.stringify(bat.body));
  const booted = await call('/api/boot_info');
  check('how the device started is read from it, its slot named as the protocol names it', booted.ok
    && JSON.stringify(booted.body) === JSON.stringify({ slot: 0, slot_name: 'A', reason: 'power on', confirmed: true, boot_count: 6 }), JSON.stringify(booted.body));
  const bonds = await call('/api/clear_bonds', {});
  check('the device is told once to forget every other computer', bonds.ok && bonds.body.cleared === true && dev.s.bonds === 1, JSON.stringify(bonds.body));
  const reads = await call('/api/prediction_input');
  check('what the model reads comes from the device, with the sources a host may point it at',
    reads.ok && reads.body.source === 'stream' && reads.body.sources.join() === 'stream,natural,own_chain'
    && reads.body.description.startsWith('high-pass 0.5 Hz') && reads.body.stages[0].name === 'highpass', JSON.stringify(reads.body).slice(0, 200));
  const natural = await call('/api/prediction_input', { source: 'natural' });
  check('the model is pointed at the natural signal and the device reads it back, the stream untouched',
    natural.ok && natural.body.source === 'natural' && natural.body.description === 'natural signal' && dev.s.input.source === 1 && dev.s.streaming,
    JSON.stringify(natural.body));
  const ownChain = await call('/api/prediction_input', { source: 'own_chain', chain: { highpass_hz: 1, lowpass_hz: 40, notches: [[48, 52]] } });
  check('a chain of the model\'s own is set from the device\'s catalog and read back', ownChain.ok && ownChain.body.source === 'own_chain'
    && ownChain.body.description === 'high-pass 1 Hz, notch 48 to 52 Hz, low-pass 40 Hz' && dev.s.streaming, JSON.stringify(ownChain.body));
  const synthetic = await call('/api/prediction_input', { source: 'synthetic' });
  check('a source a host may not ask for is refused in the program\'s words', synthetic.status === 409
    && synthetic.body === "the model can read the stream as it is, the natural signal or a chain of its own, not \"synthetic\"", synthetic.body);
  await call('/api/prediction_input', { source: 'stream' });
  const kinds = await call('/api/pipeline_catalog');
  check('the stage kinds come from the device\'s own catalog, in the program\'s form', kinds.ok && JSON.stringify(kinds.body) === JSON.stringify([
    { kind: 1, class: 'map', params: 1, max_instances: 1, name: 'highpass' }, { kind: 2, class: 'map', params: 1, max_instances: 1, name: 'lowpass' },
    { kind: 3, class: 'map', params: 2, max_instances: 8, name: 'notch' }]), JSON.stringify(kinds.body));
  const noDiag = await call('/api/bias_diagnostic');
  check('a device that drives no bias electrode is not asked for its output, and says why in the library\'s words', noDiag.status === 409
    && noDiag.body === 'this device does not drive a bias electrode: it does not claim the bias electrode capability'
    && !dev.ops.writes.includes('get_bias_diagnostic'), noDiag.body);

  /* The update, on a link of its own with short times, its own stand-ins,
     its own copy of the update site and its own storage, so nothing here
     touches the device the other checks use. Each way an update can go
     that the page alone meets has its check. */
  {
    const MU = 'e2f9b60f411f0e73', MU_NAME = 'Mu 171K', enc = t => new TextEncoder().encode(t);
    // The chooser these checks open is the browser's, which the checks after
    // them count for the main link alone.
    const askedBefore = asked;
    const updSite = new Map(), updFetched = [], hangs = new Set();
    let unreachable = false;
    const STORE = new Map();
    const storage = { getItem: k => STORE.has(k) ? STORE.get(k) : null, setItem: (k, v) => STORE.set(k, String(v)), removeItem: k => STORE.delete(k) };
    const locksU = new Locks(), rootU = new DirH();
    const envU = { ...env, storage, locks: locksU, storageRoot: async () => rootU, updateSource: 'https://updates.example/release',
      updateTimes: { fetch: 1, drop: 1.2, boot: 0.3, first: 0.1, longest: 0.2, listen: 0.6, limit: 2.5 },
      fetchUpdate: async url => {
        updFetched.push(url);
        const k = url.replace(/^https:\/\/updates\.example\/release\//, '');
        if (hangs.has(k)) return new Promise(() => {});
        if (unreachable) throw new TypeError('Failed to fetch');
        const b = updSite.get(k);
        if (!b) throw new Error(`the update source answered 404 for ${url}`);
        return b.slice();
      } };
    /* An update file as IntoMind builds one: its envelope, then what the
       stand-in reads where a device decrypts: the security counter, a flag
       for damage and one for a signature not IntoMind's, then the
       firmware's version or the model's id. */
    function updateFile(target, copy, { version = [1, 4, 6], counter = 5, model = MU, damaged = false, unsigned = false, key = 1, n = 9000 } = {}) {
      const out = new Uint8Array(P.ENVELOPE_LEN + n);
      out.set(P.encodeEnvelope({ target, slotLink: target === 'app' ? copy : 0xff, keyId: key, nonce: new Uint8Array(16).fill(7), plainLen: n }));
      const body = [counter, (damaged ? 1 : 0) | (unsigned ? 2 : 0), ...(target === 'app' ? version : [...P.fromHex(model)])];
      out.set(body, P.ENVELOPE_LEN);
      for (let i = P.ENVELOPE_LEN + body.length; i < out.length; i++) out[i] = (i * 7) & 0xff;
      return out;
    }
    /* The site's list of devices, and a model's list of heads, as the
       download repository writes them, and a head file in the form the site
       serves one: it begins IMHD, its name is at bytes 10 to 26, zero padded,
       and the id of the model it was trained with at bytes 32 to 40. */
    const devicesJson = entries => enc(JSON.stringify({ devices: entries.map(([name, folder, hardware]) => ({ name, folder, hardware })) }, null, 2));
    const HEADS = [{ name: 'age', gives: 'age, in years', file: 'age.imh' }, { name: 'sex', gives: 'a score, higher for female', file: 'sex.imh' }];
    const headsJson = entries => enc(JSON.stringify({ heads: entries }, null, 2));
    function headFile(name, inDim = 96) {
      const b = P.buildHead([Array.from({ length: inDim }, () => 3)], [0], [1], { name, encoderId: MU });
      if (new TextDecoder().decode(b.subarray(0, 4)) !== 'IMHD' || P.toHex(b.subarray(32, 40)) !== MU) throw new Error('not in the form the site serves');
      return b;
    }
    /* What a release puts on the site, as the download repository builds it:
       the list of devices, a One on hardware 1.1.7 in the folder `device`,
       what that folder offers and its firmware, the model, and with `heads`
       the model's list of heads and each head's file. */
    function release(firmware = '1.4.6', { model = MU, files = {}, device = 'one', heads = false } = {}) {
      updSite.clear();
      const v = firmware.split('.').map(Number), folder = device + '/fw/' + firmware.replace(/\./g, '-');
      updSite.set('devices.json', devicesJson([['IntoMind One', device, ['1.1.7']]]));
      updSite.set(device + '/latest.json', enc(JSON.stringify({ firmware, model: { name: MU_NAME, id: model } })));
      updSite.set(folder + '/app-a.imup', updateFile('app', 0, { version: v }));
      updSite.set(folder + '/app-b.imup', updateFile('app', 1, { version: v }));
      updSite.set('model/mu-171k/weights.imup', updateFile('weights', null, { model }));
      if (heads) {
        updSite.set('model/mu-171k/heads.json', headsJson(HEADS));
        for (const h of HEADS) updSite.set('model/mu-171k/head/' + h.file, headFile(h.name));
      }
      for (const [k, b] of Object.entries(files)) updSite.set(k, b);
    }
    // The package's clock check, which the page runs, asks each device for
    // its clock every 0.05 s on the links made here.
    const chainLoop = pkg.DaisyChain.prototype.resyncLoop;
    pkg.DaisyChain.prototype.resyncLoop = function (periodS, signal) { return chainLoop.call(this, 0.05, signal); };
    const msgsU = [];
    let linkU = makeBrowserLink(pkg, envU);
    linkU.listen(m => msgsU.push(m));
    const lastU = () => [...msgsU].reverse().find(m => m.type === 'status') || {};
    const entryU = id => (lastU().linked || []).find(x => x.device === id);
    const updOf = id => (entryU(id) || {}).update;
    const callU = async (path, body) => {
      const r = await linkU.fetch(path, body === undefined ? {} : { method: 'POST', body: JSON.stringify(body) });
      return { ok: r.ok, status: r.status, body: r.ok ? await r.json() : await r.text() };
    };
    const W = JSON.parse(readFileSync(join(HERE, 'update-words.json'), 'utf8'));
    const say = (g, k, v = {}) => Object.entries(v).reduce((t, [a, b]) => t.split('{' + a + '}').join(String(b)), W[g][k]);
    const SITE = 'updates.example/release';
    let units = 0;
    async function unit(opts = {}) {
      const n = ++units, id = `upd-${n}`, hw = opts.hw || ('d' + n.toString(16)).padEnd(16, '0');
      const sd = standIn({ id, hw, name: `Unit ${n}`, patch: opts.patch ?? 5, hardware: opts.hardware === undefined ? '010107' : opts.hardware });
      Object.assign(sd.s, opts.s || {});
      if (opts.s && opts.s.copies) sd.start('power on');
      offered = sd.device; await linkU.choose(); offered = null;
      await until(`unit ${n} connects`, () => entryU(id) && entryU(id).connected && (opts.idle || entryU(id).live));
      // With `check: false`, what the site offers is left to the read the
      // page makes as the device connects.
      if (opts.check !== false) await callU('/api/update/check', {});
      return { id, hw, sd };
    }
    async function letGo(u) { await callU('/api/disconnect', { device: u.id }); clearInterval(u.sd.feeder); }
    const press = (u, what = 'firmware') => callU('/api/update/start', { device: u.id, what });
    async function ended(u, ms = 20000) {
      await until(`the update of ${u.id} ends`, () => { const x = updOf(u.id); return x && !x.running && x.said; }, ms);
      return updOf(u.id);
    }
    const reason = (k, v) => say('reasons', k, v);
    const sha8 = b => P.toHex(sha256(b).subarray(0, 8));
    const appState = u => u.sd.s.copies.map(c => c.version.join('.'));

    release('1.4.6');
    // The whole update, from a device that streams.
    {
      const u = await unit();
      const up = updOf(u.id);
      check('the section offers firmware 1.4.6, and reads the model by its name', up.firmware === 'available' && up.model === 'other'
        && up.model_name === MU_NAME && up.latest.model.id === MU, JSON.stringify(up));
      await until('a status report gives the battery', () => entryU(u.id).battery_percent === 61);
      const heard0 = u.sd.heard.length, writes0 = u.sd.ops.writes.length, connects0 = u.sd.s.connects, m0 = msgsU.length;
      const pressed = await press(u);
      const done = await ended(u);
      const seen = [...new Set(msgsU.slice(m0).filter(m => m.type === 'status').map(m => ((m.linked || []).find(x => x.device === u.id) || {}).update)
        .filter(x => x && x.said).map(x => x.said))];
      await until('the stream is back', () => entryU(u.id).live && u.sd.s.streaming);
      check('a firmware update runs both passes and ends with done.firmware, and the device holds the new firmware in both copies',
        pressed.ok && done.said === say('done', 'firmware', { to: '1.4.6' }) && appState(u).join() === '1.4.6,1.4.6'
        && u.sd.s.boot.slotState === 1 && u.sd.ops.updates.filter(o => o === 'activate').length === 2, JSON.stringify([done, appState(u), u.sd.ops.updates.slice(-12)]));
      const ops = u.sd.ops.writes.slice(writes0), times = ops.filter(o => o === 'time_sync').length;
      void heard0;
      // The update's own: its checks, the stream stopped, the connect steps
      // after each restart, and the stream started again once it ends.
      const flows = new Set(['get_battery', 'get_boot_info', 'get_model_info', 'stop_stream', 'set_leadoff', 'set_embeddings', 'time_sync',
        'get_pipeline', 'get_indicator', 'get_model_interval', 'get_name', 'set_samples_per_packet', 'reset_epoch', 'start_stream']);
      // Five clock exchanges calibrate each connection: any beyond those are
      // the chain's clock check, which ran, and none reached the device
      // while a file was carried to it.
      check('between the press and the end only the update\'s own messages and the chain\'s clock check reached the device, the clock check asked nothing during a transfer, and none was lost',
        ops.every(o => flows.has(o)) && times > 5 * (u.sd.s.connects - connects0) && !u.sd.duringTransfer.includes('time_sync')
        && u.sd.lost.length === 0 && u.sd.heard.length > heard0,
        JSON.stringify([[...new Set(ops)], times, u.sd.s.connects - connects0, u.sd.duringTransfer, u.sd.lost]));
      // The battery its status reports carried stayed in its entry while it
      // was connected, with nothing asked of it for that.
      const levels = msgsU.slice(m0).filter(m => m.type === 'status').map(m => (m.linked || []).find(x => x.device === u.id))
        .filter(x => x && x.connected).map(x => x.battery_percent);
      check('while it updated, its entry gave the battery its status reports carried whenever it was connected',
        levels.length > 0 && levels.every(v => v === 61), JSON.stringify([...new Set(levels)]));
      const steps = ['Step 1 of 2. ' + say('steps', 'fetch.firmware', { to: '1.4.6', site: SITE }), 'Step 1 of 2. ' + say('steps', 'check.first', { to: '1.4.6' }),
        'Step 1 of 2. ' + say('steps', 'restart.first', { to: '1.4.6' }), 'Step 2 of 2. ' + say('steps', 'check.backup'),
        'Step 2 of 2. ' + say('steps', 'restart.backup')];
      check('each step said its sentence, with its step of two', steps.every(t => seen.includes(t))
        && seen.some(t => /^Step 1 of 2\. Sending firmware 1\.4\.6 to the device: \d+%\.$/.test(t))
        && seen.some(t => /^Step 2 of 2\. Sending firmware 1\.4\.6 to the backup copy: \d+%\.$/.test(t)), JSON.stringify(seen));
      // The planned restart shows no drop notification, and the state reads restarting.
      check('the planned restarts said no drop, and the state read restarting then', !msgsU.some(m => m.device === u.id
        && (m.type === 'error' || (m.type === 'note' && /dropped|Reconnecting|reconnected/i.test(m.text))))
        && msgsU.some(m => m.type === 'status' && (m.linked || []).some(x => x.device === u.id && x.state === 'restarting' && !x.connected)),
        JSON.stringify(msgsU.filter(m => m.device === u.id && m.type !== 'data').map(m => m.text)));
      check('a device that streamed at the press streams again after, and its section reads up to date',
        entryU(u.id).live && u.sd.s.streaming && updOf(u.id).firmware === 'current' && STORE.size === 0, JSON.stringify(updOf(u.id)));
      check('a device that restarted in each pass is heard again on the link it has now, every subscription there',
        u.sd.heardNow(), '');
      const again = updatePanel(lastU());
      check('a device that runs the offered firmware with no note reads up to date and shows no firmware button',
        again.now === say('lines', 'firmware.current', { to: '1.4.6' }) && again.app_hidden, JSON.stringify(again));
      await letGo(u);
    }
    // An update pressed while the page's steps after a device connects still
    // run, as it can be once what the site offers is known from before,
    // waits for them to end before it sends anything: the steps start the
    // stream as they do with no press, and the update then runs as from a
    // press after them, the stream stopped, both passes sent and the stream
    // started again, with nothing said but the update's own.
    {
      let letThrough;
      const n = ++units, id = `upd-${n}`, hw = ('d' + n.toString(16)).padEnd(16, '0');
      const sd = standIn({ id, hw, name: `Unit ${n}`, patch: 5 });
      sd.s.statusHeld = new Promise(r => { letThrough = r; });
      // The press on Connect ends once the connect steps do, so it is not
      // waited for here.
      offered = sd.device; const connecting = linkU.choose(); offered = null;
      const u = { id, hw, sd };
      await until(`unit ${n} connects`, () => entryU(id) && entryU(id).connected);
      await until('the connect steps read the device\'s status', () => u.sd.s.statusHeld === null);
      const w0 = u.sd.ops.writes.length, n0 = u.sd.ops.updates.length, m0 = msgsU.length;
      const pressed = await press(u);
      await sleep(500);
      const early = u.sd.ops.writes.slice(w0).filter(o => o !== 'time_sync'), earlyUpdates = u.sd.ops.updates.slice(n0);
      letThrough();
      await connecting.catch(() => {});
      const done = await ended(u);
      await until('the stream is back after the update pressed while the device connected', () => entryU(u.id).live && u.sd.s.streaming);
      const said = msgsU.slice(m0).filter(m => m.device === u.id && (m.type === 'error' || m.type === 'note')).map(m => m.text);
      check('an update pressed while the connect steps run sends nothing until they end, then runs as from a press after them, the stream started again, and says nothing but its own',
        pressed.ok && early.length === 0 && earlyUpdates.length === 0 && done.said === say('done', 'firmware', { to: '1.4.6' })
        && appState(u).join() === '1.4.6,1.4.6' && said.length === 0,
        JSON.stringify([pressed.ok ? 'pressed' : pressed.body, early, earlyUpdates, done.said, appState(u), said]));
      await letGo(u);
    }
    // The battery.
    {
      const u = await unit({ s: { battery: { millivolts: 3500, percent: 4, chargerState: 0 } } });
      const n0 = u.sd.ops.updates.length, e0 = msgsU.length;
      await press(u);
      const low = await ended(u);
      check('at 4 percent and not plugged in the update stops before anything is sent', low.said === say('stops', 'battery')
        && u.sd.ops.updates.length === n0, low.said);
      await sleep(100);
      const errors = msgsU.slice(e0).filter(m => m.type === 'error' && m.device === u.id).map(m => m.text);
      check('a stopped update is said once as an error, in the stop\'s own sentence', JSON.stringify(errors) === JSON.stringify([say('stops', 'battery')]),
        JSON.stringify(errors));
      u.sd.s.battery = { millivolts: 3500, percent: 4, chargerState: 1 };
      await press(u);
      const plugged = await ended(u);
      u.sd.s.battery = { millivolts: 3600, percent: 5, chargerState: 0 };
      // A device on 1.4.6 now: a second update sends the second pass of 1.4.7.
      release('1.4.7');
      await callU('/api/update/check', {});
      await press(u);
      const five = await ended(u);
      check('at 4 percent plugged in, and at 5 percent, the update runs', plugged.said === say('done', 'firmware', { to: '1.4.6' })
        && five.said === say('done', 'firmware', { to: '1.4.7' }), JSON.stringify([plugged.said, five.said]));
      release('1.4.6');
      await letGo(u);
    }
    // The running copy on trial.
    {
      const u = await unit({ s: { confirmFails: true } });
      u.sd.s.boot = { ...u.sd.s.boot, slotState: 0 };
      const n0 = u.sd.ops.updates.length;
      await press(u);
      const trial = await ended(u);
      check('a running copy on trial at the press stops before anything is sent', trial.said === say('stops', 'starting')
        && u.sd.ops.updates.length === n0, trial.said);
      await letGo(u);
    }
    // The site.
    {
      const u = await unit();
      const n0 = u.sd.ops.updates.length, said = [];
      const tryOnce = async () => { await press(u); said.push((await ended(u)).said); };
      unreachable = true; await tryOnce(); unreachable = false;
      updSite.delete('one/fw/1-4-6/app-b.imup'); await tryOnce(); release('1.4.6');
      hangs.add('one/fw/1-4-6/app-b.imup'); await tryOnce(); hangs.clear();
      updSite.set('one/fw/1-4-6/app-b.imup', updateFile('app', 0)); await tryOnce(); release('1.4.6');
      for (const odd of ['<html>', JSON.stringify({ firmware: '1.4.6', model: { name: MU_NAME } })]) {
        updSite.set('one/latest.json', enc(odd)); await tryOnce(); release('1.4.6');
      }
      const stop = r => say('stops', 'fetch.firmware', { to: '1.4.6', site: SITE, reason: r });
      const plain = say('stops', 'fetch.firmware.plain', { to: '1.4.6', site: SITE });
      check('the site unreachable, answering an error and never answering each stop with its reason, a file that is not the update asked for and a list that cannot be read or names no model with a name and an id each stop with no reason, and nothing is sent',
        JSON.stringify(said) === JSON.stringify([stop(reason('site.unreachable')), stop(reason('site.status', { status: 404 })),
          stop(reason('site.timeout', { seconds: 1 })), plain, plain, plain]) && u.sd.ops.updates.length === n0, JSON.stringify(said));
      await letGo(u);
    }
    // A link that drops while sending, and the same press again.
    {
      const u = await unit();
      u.sd.s.dropAt = { target: 'app', bytes: 5000 };
      await press(u);
      const stopped = await ended(u);
      const held = u.sd.s.update.held.length;
      check('a link that drops while sending stops the update, saying the device runs what it ran',
        stopped.said === say('stops', 'send.first', { to: '1.4.6', was: '1.4.5', reason: reason('link') }), stopped.said);
      await linkU.choose(u.id);
      await until('it is back', () => entryU(u.id).connected);
      const starts0 = u.sd.s.starts.length;
      await press(u);
      const done = await ended(u);
      const resumed = u.sd.s.starts.slice(starts0);
      check('the same press resumes from the device\'s own count and finishes both passes',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && resumed[0] >= held && appState(u).join() === '1.4.6,1.4.6',
        JSON.stringify([done.said, held, resumed]));
      await letGo(u);
    }
    // Part of another file.
    {
      const u = await unit({ idle: true });
      const other = updateFile('app', 1, { version: [1, 4, 9] });
      u.sd.s.update = { target: 'app', slot: 0, total: other.length, id: sha8(other), held: [...other.slice(0, 4128)], state: 'receiving',
        refusal: null, verified: false, flushed: 1, written: false, copy: 1 };
      await press(u);
      const done = await ended(u);
      const ups = u.sd.ops.updates;
      check('a device holding part of another file is told to drop it, and the update runs', done.said === say('done', 'firmware', { to: '1.4.6' })
        && ups.indexOf('abort') > ups.indexOf('start') && ups.indexOf('abort') >= 0, JSON.stringify([done.said, ups.slice(0, 6)]));
      await letGo(u);
    }
    // Restarted after a broken transfer.
    {
      const u = await unit({ idle: true });
      const file = updSite.get('one/fw/1-4-6/app-b.imup');
      u.sd.s.update = { target: 'app', slot: 0, total: file.length, id: sha8(file), held: [...file.slice(0, 4128)], state: 'receiving',
        refusal: null, verified: false, flushed: 1, written: false, copy: 1 };
      u.sd.restart('software');
      // Back, and its connect steps done, which end with its stream started.
      await until('it is back from its restart', () => entryU(u.id).connected && entryU(u.id).live, 10000);
      const starts0 = u.sd.s.starts.length;
      await press(u);
      const done = await ended(u);
      check('a device restarted after a broken transfer is sent the file from the start, and finishes',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && u.sd.s.starts[starts0] === 0 && appState(u).join() === '1.4.6,1.4.6',
        JSON.stringify([done.said, u.sd.s.starts]));
      await letGo(u);
    }
    // A leftover of the same file whose bytes do not match it, as an older
    // sender that lost a piece in the middle leaves it: the device carries
    // on from its own count, and the first progress check finds its
    // checksum differs from the file's. For the firmware, and for a model,
    // changed and installed.
    for (const [what, opts, target, path] of [['firmware', { idle: true }, 'app', 'one/fw/1-4-6/app-b.imup'],
      ['a model change', { idle: true, patch: 7 }, 'weights', 'model/mu-171k/weights.imup'],
      ['a model install', { idle: true, patch: 7, s: { modelWorks: false } }, 'weights', 'model/mu-171k/weights.imup']]) {
      const u = await unit(opts);
      const line = updOf(u.id).model;
      u.sd.hold(target, updSite.get(path), 4128, true);
      const n0 = u.sd.ops.updates.length, starts0 = u.sd.s.starts.length;
      await press(u, target === 'app' ? 'firmware' : 'model');
      const done = await ended(u);
      const ups = u.sd.ops.updates.slice(n0).filter(o => o === 'start' || o === 'abort');
      const want = target === 'app' ? say('done', 'firmware', { to: '1.4.6' }) : say('done', 'model', { model: MU_NAME });
      check(`${what}: a device holding part of the same file with bytes that do not match it is told to drop it and sent the file from the start in the same press, and the update ends as it should`,
        done.said === want && ups.slice(0, 3).join() === 'start,abort,start' && u.sd.s.starts.slice(starts0, starts0 + 2).join() === '4128,0'
        && (target === 'app' ? appState(u).join() === '1.4.6,1.4.6' : u.sd.s.modelWorks && u.sd.s.model === MU)
        && (target === 'app' || line === (what === 'a model install' ? 'broken' : 'other')),
        JSON.stringify([line, done.said, ups, u.sd.s.starts.slice(starts0)]));
      await letGo(u);
    }
    // The mismatch repeats each time the package sends the file again from
    // the start, at each smaller size, 101 and 20, and the page sends
    // nothing again for it.
    {
      const u = await unit({ idle: true });
      u.sd.hold('app', updSite.get('one/fw/1-4-6/app-b.imup'), 4128, true);
      u.sd.s.garbles = 2;
      const n0 = u.sd.ops.updates.length, starts0 = u.sd.s.starts.length;
      await press(u);
      const stopped = await ended(u);
      const ups = u.sd.ops.updates.slice(n0).filter(o => o === 'start' || o === 'abort');
      const starts = u.sd.s.starts.slice(starts0);
      await press(u);
      const done = await ended(u);
      check('a mismatch that repeats at each size the package sends the file again at stops the update with the reason that the file arrived damaged, the page sending nothing again for it, and the next press carries it to its end',
        stopped.said === say('stops', 'send.first', { to: '1.4.6', was: '1.4.5', reason: reason('verify.hash') })
        && ups.join() === 'start,abort,start,abort,start,abort' && starts.join() === '4128,0,0'
        && done.said === say('done', 'firmware', { to: '1.4.6' }) && appState(u).join() === '1.4.6,1.4.6',
        JSON.stringify([stopped.said, ups, starts, done.said]));
      await letGo(u);
    }
    /* The size of an update's writes. A link of 104 carries writes of 101
       bytes, and one of 23 writes of 20. A longer write it refuses, as
       BlueZ does, drops with no sign, as Chrome on a Mac does, or cuts to
       what it carries with no sign, as Android documents. A browser reports
       no size for the link, so the package starts at 244, and when a write
       is refused, or the device's progress check shows the data is not
       arriving whole, it starts the file again, at 101 and then at 20. On a
       link of 104 in each of the three ways, and on one of 23 in each, the
       update ends with done.firmware, both copies holding the new firmware,
       the file started again in each pass and nothing else asked again, and
       every sentence on the way is one the update shows on any link, the
       percentage going back only to 0, where the file starts again. A link
       of 23 that cuts each longer write to 20 bytes brings the device a
       file whose first 32 bytes are not those sent: the device refuses it
       there and answers that the transfer failed at 32, with its checksum
       over every byte of every write it was fed, and the package starts the
       file again at 101 and then at 20, the percentage never going up and
       back down. On a link of 247 the writes are of 244 bytes and nothing
       starts again, as before. */
    {
      const steps = ['fetch.firmware', 'send.first', 'check.first', 'restart.first', 'send.backup', 'check.backup', 'restart.backup'];
      const today = t => t === say('done', 'firmware', { to: '1.4.6' }) || [1, 2].some(n => steps.some(k => {
        const [a, b] = (say('steps', 'prefix', { n }) + say('steps', k, { to: '1.4.6', site: SITE, percent: '\u0000' })).split('\u0000');
        return b === undefined ? t === a : t.startsWith(a) && t.endsWith(b) && /^\d+$/.test(t.slice(a.length, t.length - b.length));
      }));
      for (const [size, way] of [[104, 'refuses'], [104, 'drops'], [104, 'cuts'], [23, 'refuses'], [23, 'drops'], [23, 'cuts'], [247, 'refuses']]) {
        const u = await unit({ idle: true });
        u.sd.s.link = { size, way };
        const n0 = u.sd.ops.updates.length, m0 = msgsU.length;
        await press(u);
        const done = await ended(u, 60000);
        const seen = [];
        for (const m of msgsU.slice(m0)) {
          const x = m.type === 'status' && (m.linked || []).find(e => e.device === u.id), said = x && x.update && x.update.said;
          if (said && seen[seen.length - 1] !== said) seen.push(said);
        }
        const again = { 104: ['abort', 'start'], 23: ['abort', 'start', 'abort', 'start'], 247: [] }[size];
        const asked = u.sd.ops.updates.slice(n0).filter(o => o !== 'query');
        const percents = [[1, 'send.first'], [2, 'send.backup']].map(([n, k]) => {
          const head = say('steps', 'prefix', { n }) + say('steps', k, { to: '1.4.6', percent: '' }).slice(0, -2);
          return seen.filter(t => t.startsWith(head)).map(t => +t.slice(head.length, -2));
        });
        const back = percents.map(p => p.slice(1).filter((v, i) => v < p[i]));
        const cut20 = size === 23 && way === 'cuts';
        check(size === 247 ? 'a firmware update on a link of 247 ends with done.firmware, nothing started again and nothing else asked, in the sentences it shows on any link'
          : `a firmware update on a link of ${size} that ${way} a longer write ends with done.firmware, the file started again in each pass as the package starts it and nothing else asked again, and only the sentences the update shows on any link, ${cut20 ? 'the percentage never going up and back down' : 'the percentage going back only to 0'}`,
          done.said === say('done', 'firmware', { to: '1.4.6' }) && appState(u).join() === '1.4.6,1.4.6'
          && asked.join() === [...['start', ...again, 'finish', 'activate'], ...['start', ...again, 'finish', 'activate']].join()
          && seen.every(today) && percents.every(p => p.length > 0) && back.every(b => b.every(v => v === 0))
          && (!cut20 || back.every(b => b.length === 0)),
          JSON.stringify([size, way, done.said, asked, seen.filter(t => !today(t)), percents]));
        await letGo(u);
      }
    }
    /* A stand-in's update service, asked as a host asks it: each request
       written, and the answer the device sends to it, in hex. */
    async function updateService(sd) {
      const svc = await (await sd.server.connect()).getPrimaryService();
      const control = await svc.getCharacteristic(P.UPDATE_CONTROL), data = await svc.getCharacteristic(P.UPDATE_DATA);
      const answers = [];
      control.addEventListener('characteristicvaluechanged', () => answers.push(new Uint8Array(control.value.buffer.slice(0))));
      await control.startNotifications();
      return {
        async ask(bytes) {
          const n = answers.length;
          await control.writeValueWithResponse(bytes);
          return (await until('the stand-in answers', () => answers.length > n, 2000)) ? P.toHex(answers[n]) : null;
        },
        write: bytes => data.writeValueWithoutResponse(bytes),
      };
    }
    const verdictCode = name => +Object.keys(P.VERIFY_RESULTS).find(k => P.VERIFY_RESULTS[k] === name);
    /* As the firmware does it. A file whose first 32
       bytes the device refuses fails there: every later write is dropped,
       a progress check says the transfer failed at 32 bytes, with the
       checksum over the whole write that brought the 32nd byte on firmware
       1.4.6 and over those 32 bytes from 1.4.7, and FINISH answers with the
       device's verdict, no transfer on 1.4.6 and verification failed from
       1.4.7. A model's transfer refused so leaves the model stopped until
       that FINISH, or an ABORT, after which it runs again, since nothing
       was written. */
    for (const [patch, [target, file, verdict, end]] of [6, 7].flatMap(p => [['app', updateFile('app', 1, { key: 2 }), 'key id', 'finish'],
      ['app', updateFile('app', 0), 'slot', 'finish'], ['weights', updateFile('weights', null, { key: 2 }), 'key id', 'finish'],
      ['weights', updateFile('weights', null, { key: 2 }), 'key id', 'abort']].map(c => [p, c]))) {
      const sd = standIn({ id: 'refused-at-32', patch });
      const service = await updateService(sd);
      const started = await service.ask(P.encodeUpdateStart(target, 0, file.length, sha256(file).subarray(0, 8)));
      const first = file.slice(0, 244);
      await service.write(first);
      await service.write(file.slice(244, 488));
      const stopped = sd.s.modelStopped;
      const checked = await service.ask(P.encodeUpdateOp('query'));
      const ended = await service.ask(P.encodeUpdateOp(end));
      const state = new Uint8Array(9), v = new DataView(state.buffer);
      state[0] = 3; v.setUint32(1, 32, true); v.setUint32(5, crc32(patch >= 7 ? first.slice(0, 32) : first), true);
      check(`a ${target === 'app' ? 'firmware' : 'model'} file refused at its first 32 bytes for its ${verdict} on firmware 1.4.${patch}, then ${end === 'finish' ? 'finished' : 'aborted'}, is answered as the firmware answers it: failed at 32 bytes with the checksum over ${patch >= 7 ? 'those 32 bytes' : 'the whole first write'}, ${end === 'finish' ? (patch >= 7 ? 'verification failed' : 'no transfer') + ' with the verdict at finish' : 'aborted'}, and a model stopped until then and running after`,
        started !== null && started.startsWith(P.toHex(Uint8Array.of(P.UPDATE_OPS.start, 0)))
        && checked === P.toHex(Uint8Array.of(P.UPDATE_OPS.query, 0, ...state))
        && ended === P.toHex(end === 'finish' ? Uint8Array.of(P.UPDATE_OPS.finish, patch >= 7 ? 6 : 4, verdictCode(verdict)) : Uint8Array.of(P.UPDATE_OPS.abort, 0))
        && stopped === (target === 'weights') && !sd.s.modelStopped && sd.s.modelWorks,
        JSON.stringify([started, checked, ended, stopped, sd.s.modelStopped, sd.s.modelWorks]));
      clearInterval(sd.feeder); sd.server.disconnect();
    }
    /* As the firmware does it. FINISH asked again after one that verified
       finds no transfer under way, and answers no transfer with the verdict
       it holds, verified, without verifying again. The transfer stays
       verified, so ACTIVATE still puts it in force, and a model's transfer
       ends there, its model working no more, since its weights were
       written. */
    for (const [target, file] of [['app', updateFile('app', 1)], ['weights', updateFile('weights', null)]]) {
      const sd = standIn({ id: 'finished-twice', patch: 7 });
      const service = await updateService(sd);
      await service.ask(P.encodeUpdateStart(target, 0, file.length, sha256(file).subarray(0, 8)));
      for (let at = 0, n = 1; at < file.length; at += 244, n++) {
        await service.write(file.slice(at, at + 244));
        if (n % 8 === 0) await service.ask(P.encodeUpdateOp('query'));
      }
      const verified = await service.ask(P.encodeUpdateOp('finish'));
      const again = await service.ask(P.encodeUpdateOp('finish'));
      const model = [sd.s.modelStopped, sd.s.modelWorks];
      const activated = await service.ask(P.encodeUpdateOp('activate'));
      await until('it is back from its restart', () => sd.s.on && sd.s.boot.bootCount === 7, 3000);
      const inForce = target === 'app' ? sd.s.boot.activeSlot === 1 && sd.s.copies[1].version.join('.') === '1.4.6'
        : sd.s.modelWorks && sd.s.model === MU;
      check(`a ${target === 'app' ? 'firmware' : 'model'} file finished again after it verified is answered as the firmware answers it: no transfer with the verdict it holds, verified, ${target === 'app' ? 'the model untouched' : 'the model working no more'}, and ACTIVATE still puts the file in force`,
        verified === '030000' && again === '030400' && JSON.stringify(model) === JSON.stringify([false, target === 'app'])
        && activated === '0400' && inForce, JSON.stringify([verified, again, model, activated, sd.s.boot, sd.s.model]));
      clearInterval(sd.feeder); sd.server.disconnect();
    }
    // The device refuses the file, at its first 32 bytes and at FINISH.
    {
      const u = await unit({ idle: true });
      const said = [];
      let first = null;
      for (const f of [{ key: 2 }, { damaged: true }, { unsigned: true }, { counter: 3 }]) {
        updSite.set('one/fw/1-4-6/app-b.imup', updateFile('app', 1, f));
        const n0 = u.sd.ops.updates.length;
        await press(u);
        said.push((await ended(u)).said);
        if (!first) first = { ops: u.sd.ops.updates.slice(n0).join(), copies: appState(u).join(), connected: entryU(u.id).connected };
      }
      release('1.4.6');
      check('a device that refuses the file at its first 32 bytes stops the update in the refusal\'s sentence with the device\'s reason, as a file refused at the end is said: the package asks FINISH for the verdict and tells the device to drop the file, nothing else is sent, and the device runs what it ran',
        said[0] === say('stops', 'refused.first', { to: '1.4.6', was: '1.4.5', reason: reason('verify.key') })
        && first.ops === 'start,query,finish,abort' && first.copies === '1.4.5,1.4.5' && first.connected, JSON.stringify([said[0], first]));
      check('FINISH refusing a damaged file, a wrong signature and an older file gives each reason',
        JSON.stringify(said.slice(1)) === JSON.stringify(['verify.hash', 'verify.signature', 'verify.counter']
          .map(r => say('stops', 'refused.first', { to: '1.4.6', was: '1.4.5', reason: reason(r) }))), JSON.stringify(said.slice(1)));
      await letGo(u);
    }
    // ACTIVATE refused, which the page reads through the package as
    // the program reads it through the library, with each status the update
    // service has. The first pass stops in the sentence of a device that
    // holds the new firmware and did not restart into it, with the reason the
    // program gives that status, ACTIVATE is sent once, no restart is waited
    // for, and the device runs what it ran. The same press then tries again,
    // and an ACTIVATE the device accepts restarts it, and the update ends.
    {
      const u = await unit({ idle: true });
      const said = [], once = [];
      for (const code of [1, 2, 3, 4, 5, 6]) {
        u.sd.s.refuseActivate = code;
        const n0 = u.sd.ops.updates.length, b0 = u.sd.s.boot.bootCount, c0 = u.sd.s.connects;
        await press(u);
        said.push((await ended(u)).said);
        once.push(u.sd.ops.updates.slice(n0).filter(o => o === 'activate').length === 1 && u.sd.s.boot.bootCount === b0
          && u.sd.s.connects === c0 && entryU(u.id).connected);
      }
      const want = ['unknown', 'unknown', 'device.busy', 'unknown', 'device.memory', 'unknown']
        .map(r => say('stops', 'restart.first', { to: '1.4.6', was: '1.4.5', reason: reason(r) }));
      check('ACTIVATE refused with each status, invalid argument, unsupported, busy, no transfer, flash and verification failed, stops the first pass in restart.first with the reason the program gives that status, ACTIVATE sent once and no restart waited for, and the device runs what it ran',
        JSON.stringify(said) === JSON.stringify(want) && once.every(Boolean) && appState(u).join() === '1.4.5,1.4.5',
        JSON.stringify([said, once, appState(u)]));
      u.sd.s.refuseActivate = null;
      await press(u);
      const done = await ended(u);
      check('the same press then tries again, an ACTIVATE the device accepts restarts it in each pass, and the update ends with done.firmware',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && appState(u).join() === '1.4.6,1.4.6', done.said);
      await letGo(u);
    }
    // In the one pass of Finish, and in a model change, ACTIVATE
    // refused stops in the program's sentences, the update not finished and
    // the model not running, each with the reason.
    {
      const hw = 'f1e1000000000000';
      STORE.set('ncc.updates', JSON.stringify({ [hw]: { firmware: '1.4.6', backup: 'unfinished' } }));
      const u = await unit({ idle: true, patch: 6, hw });
      const pending = updOf(u.id).firmware;
      u.sd.s.refuseActivate = 5;
      const n0 = u.sd.ops.updates.length, b0 = u.sd.s.boot.bootCount;
      await press(u);
      const stopped = await ended(u);
      const ups = u.sd.ops.updates.slice(n0);
      check('ACTIVATE refused in the one pass of Finish the update stops with the update not finished, with the reason, ACTIVATE sent once and no restart waited for',
        pending === 'unfinished' && stopped.said === say('stops', 'unfinished', { to: '1.4.6', reason: reason('device.memory') })
        && ups.filter(o => o === 'start').length === 1 && ups.filter(o => o === 'activate').length === 1 && u.sd.s.boot.bootCount === b0
        && JSON.parse(STORE.get('ncc.updates'))[hw].backup === 'unfinished', JSON.stringify([pending, stopped.said, ups, STORE.get('ncc.updates')]));
      STORE.delete('ncc.updates');
      await letGo(u);
      const m = await unit({ idle: true, patch: 7 });
      m.sd.s.refuseActivate = 5;
      const m0 = m.sd.ops.updates.length, mb0 = m.sd.s.boot.bootCount;
      await press(m, 'model');
      const broken = await ended(m);
      const mups = m.sd.ops.updates.slice(m0);
      check('ACTIVATE refused in a model change stops with the model not running until a model is installed, with the reason, ACTIVATE sent once and no restart waited for',
        broken.said === say('stops', 'model.broken', { model: MU_NAME, reason: reason('device.memory') })
        && mups.filter(o => o === 'activate').length === 1 && m.sd.s.boot.bootCount === mb0, JSON.stringify([broken.said, mups]));
      await letGo(m);
    }
    /* A FINISH the device refuses with its status and no verdict, which the
       package throws as a refused finish with the status, stops as a file
       the device refused, with the status's reason, as the program stops
       it: in the first pass of a firmware update the refused file's
       sentence, in the one pass of Finish the update not finished, and in a
       model's change the model not running, since its weights were
       written. */
    {
      const u = await unit({ idle: true });
      const said = [];
      for (const code of [4, 5]) {
        u.sd.s.refuseFinish = code;
        await press(u);
        said.push((await ended(u)).said);
      }
      check('a FINISH refused with no transfer, or flash, and no verdict stops the first pass in the refused file\'s sentence with the status\'s reason, and the device runs what it ran',
        JSON.stringify(said) === JSON.stringify(['unknown', 'device.memory'].map(r => say('stops', 'refused.first', { to: '1.4.6', was: '1.4.5', reason: reason(r) })))
        && appState(u).join() === '1.4.5,1.4.5' && entryU(u.id).connected, JSON.stringify(said));
      await letGo(u);
      const hw = 'f2e1000000000000';
      STORE.set('ncc.updates', JSON.stringify({ [hw]: { firmware: '1.4.6', backup: 'unfinished' } }));
      const f = await unit({ idle: true, patch: 6, hw });
      f.sd.s.refuseFinish = 4;
      await press(f);
      const unfinished = await ended(f);
      check('a FINISH refused with a status and no verdict in the one pass of Finish the update stops with the update not finished, with the status\'s reason',
        unfinished.said === say('stops', 'unfinished', { to: '1.4.6', reason: reason('unknown') }), unfinished.said);
      STORE.delete('ncc.updates');
      await letGo(f);
      const m = await unit({ idle: true, patch: 7 });
      m.sd.s.refuseFinish = 4;
      await press(m, 'model');
      const broken = await ended(m);
      check('a FINISH refused with a status and no verdict in a model change stops with the model not running, with the status\'s reason',
        broken.said === say('stops', 'model.broken', { model: MU_NAME, reason: reason('unknown') }) && !m.sd.s.modelWorks, broken.said);
      await letGo(m);
    }
    /* An ACTIVATE whose write fails, as when the device loses it with no
       answer and the system gives up on it, never reached the device, so
       nothing is set to start: the update stops with the reason of a link
       that dropped, as the program stops it, in the first pass of a
       firmware update in the sentence of a device that holds the new
       firmware and did not restart into it, in the one pass of Finish the
       update not finished, and in a model's change the model not running,
       as for an ACTIVATE refused. It is sent once, and no restart is waited
       for, nor said to come at the next switching on. */
    {
      const endsOrWaits = async (u, waits) => {
        await until(`the update of ${u.id} ends or waits`, () => { const x = updOf(u.id); return x && x.said && (!x.running || x.said === waits); }, 20000);
        return updOf(u.id);
      };
      const lostActivate = u => u.sd.lost.filter(l => l[2] === 'activate').length;
      const u = await unit({ idle: true });
      u.sd.s.loses.add('activate');
      const b0 = u.sd.s.boot.bootCount;
      await press(u);
      const first = await endsOrWaits(u, say('stops', 'unanswered.firmware', { to: '1.4.6' }));
      check('an ACTIVATE whose write fails stops the first pass in restart.first with the reason of a link that dropped, sent once, with no restart waited for, nothing marked, and the device running what it ran',
        first.said === say('stops', 'restart.first', { to: '1.4.6', was: '1.4.5', reason: reason('link') }) && !first.running
        && lostActivate(u) === 1 && u.sd.s.boot.bootCount === b0 && u.sd.s.marked === null && appState(u).join() === '1.4.5,1.4.5',
        JSON.stringify([first, lostActivate(u), u.sd.s.marked]));
      u.sd.s.loses.clear();
      await press(u);
      const done = await ended(u);
      check('the same press then carries the update to its end', done.said === say('done', 'firmware', { to: '1.4.6' }), done.said);
      await letGo(u);
      const hw = 'f3e1000000000000';
      STORE.set('ncc.updates', JSON.stringify({ [hw]: { firmware: '1.4.6', backup: 'unfinished' } }));
      const f = await unit({ idle: true, patch: 6, hw });
      f.sd.s.loses.add('activate');
      await press(f);
      const unfinished = await endsOrWaits(f, say('stops', 'unanswered.firmware', { to: '1.4.6' }));
      check('an ACTIVATE whose write fails in the one pass of Finish the update stops with the update not finished, with the reason of a link that dropped',
        unfinished.said === say('stops', 'unfinished', { to: '1.4.6', reason: reason('link') }) && !unfinished.running, JSON.stringify(unfinished));
      STORE.delete('ncc.updates');
      await letGo(f);
      const m = await unit({ idle: true, patch: 7 });
      m.sd.s.loses.add('activate');
      await press(m, 'model');
      const broken = await endsOrWaits(m, say('stops', 'unanswered.model', { model: MU_NAME }));
      check('an ACTIVATE whose write fails in a model change stops with the model not running, with the reason of a link that dropped',
        broken.said === say('stops', 'model.broken', { model: MU_NAME, reason: reason('link') }) && !broken.running, JSON.stringify(broken));
      await letGo(m);
    }
    // ACTIVATE with no answer, and the device not restarting. The
    // package waits for the answer and gives up, the page waits for the
    // restart as after any ACTIVATE not refused, sees none, and says the
    // device starts the new firmware the next time it is switched on.
    {
      const u = await unit({ idle: true, s: { activateAnswerUnsent: true } });
      await press(u);
      await until('the update says the device starts it next time', () => (updOf(u.id) || {}).said === say('stops', 'unanswered.firmware', { to: '1.4.6' }), 15000);
      check('ACTIVATE sent once with no answer and no restart has the device said to hold the new firmware for its next start, and the update waits',
        updOf(u.id).running && entryU(u.id).connected && !msgsU.some(m => m.type === 'error' && m.device === u.id)
        && u.sd.ops.updates.filter(o => o === 'activate').length === 1, JSON.stringify(updOf(u.id)));
      u.sd.s.activateAnswerUnsent = false;
      u.sd.switchOffAndOn();
      await until('it is off', () => !entryU(u.id).connected);
      await sleep(400);
      await linkU.choose(u.id);
      const done = await ended(u);
      check('switched off and on and connected, the pass is judged and the update carries on to its end',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && u.sd.ops.updates.filter(o => o === 'activate').length === 2, done.said);
      await letGo(u);
    }
    // The answer to ACTIVATE lost, the device restarting.
    {
      const u = await unit({ idle: true, s: { activateAnswerLost: true } });
      await press(u);
      const done = await ended(u);
      check('an answer to ACTIVATE lost while the device restarts is not asked again, and the update goes on from the drop',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && u.sd.ops.updates.filter(o => o === 'activate').length === 2, done.said);
      await letGo(u);
    }
    // The drop seen late.
    {
      const u = await unit({ idle: true });
      u.sd.s.dropUnseen = true;
      await press(u);
      const done = await ended(u);
      check('a drop seen late has the boot information asked, the link closed from this side, and the device connected again and judged',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && appState(u).join() === '1.4.6,1.4.6', done.said);
      await letGo(u);
    }
    // A device that does not come back, and a system that refuses.
    for (const away of [true, false]) {
      const u = await unit({ idle: true });
      if (away) u.sd.reach.away = true; else u.sd.s.refuseConnections = true;
      await press(u);
      await until('the update waits for a press on Connect', () => (updOf(u.id) || {}).said === say('steps', 'wait'), 15000);
      const waiting = updOf(u.id).running && !msgsU.some(m => m.type === 'error' && m.device === u.id);
      u.sd.reach.away = false; u.sd.s.refuseConnections = false;
      await until('it is on', () => u.sd.s.on);
      await linkU.choose(u.id);
      const done = await ended(u);
      check(`${away ? 'a device not back in time' : 'a reconnect the system refuses'} asks for Connect and does not stop, and the press carries the update on`,
        waiting && done.said === say('done', 'firmware', { to: '1.4.6' }), done.said);
      await letGo(u);
    }
    // The first pass judged.
    for (const [s, key] of [[{ newCopyCrashes: true }, 'back.first'], [{ ignoresMark: true }, 'same.first'],
      [{ confirmFails: true }, 'starting.after']]) {
      const u = await unit({ idle: true, s });
      await press(u);
      const stopped = await ended(u);
      check(`the first pass judged by the copy the device runs and its state: ${key}`,
        stopped.said === say('stops', key, { to: '1.4.6', was: '1.4.5' }) && u.sd.ops.updates.filter(o => o === 'start').length === 1,
        JSON.stringify([stopped.said, u.sd.ops.updates]));
      await letGo(u);
    }
    // The second pass dropped, the note, and Finish the update.
    {
      const u = await unit({ idle: true });
      u.sd.s.dropAt = { target: 'app', copy: 0, bytes: 5000 };
      await press(u);
      const stopped = await ended(u);
      check('a link that drops in the second pass stops with the update not finished',
        stopped.said === say('stops', 'unfinished', { to: '1.4.6', reason: reason('link') })
        && JSON.parse(STORE.get('ncc.updates'))[u.hw].firmware === '1.4.6', JSON.stringify([stopped.said, STORE.get('ncc.updates')]));
      await linkU.choose(u.id);
      await until('it is back', () => entryU(u.id).connected);
      const panel = updatePanel(lastU());
      check('the section then reads the update not finished, with Finish the update', updOf(u.id).firmware === 'unfinished'
        && panel.now === say('lines', 'firmware.unfinished', { to: '1.4.6' }) && panel.app_text === say('buttons', 'finish')
        && !panel.app_hidden, JSON.stringify(panel));
      // The note outlasts the page, and is the device's own.
      const reloaded = makeBrowserLink(pkg, envU), seenR = [];
      reloaded.listen(m => seenR.push(m));
      await linkU.fetch('/api/disconnect', { method: 'POST', body: JSON.stringify({ device: u.id }) });
      const swap = linkU; linkU = reloaded;
      await linkU.fetch('/api/update/check', { method: 'POST', body: '{}' });
      offered = u.sd.device; await linkU.choose(); offered = null;
      await until('the reloaded page has it', () => { const x = [...seenR].reverse().find(m => m.type === 'status'); return x && (x.linked || []).some(e => e.device === u.id && e.connected); });
      const after = ([...seenR].reverse().find(m => m.type === 'status').linked.find(e => e.device === u.id) || {}).update;
      msgsU.push(...seenR); seenR.length = 0; reloaded.listen(m => msgsU.push(m));
      const other = await unit({ idle: true, patch: 6 });
      const stray = { ...JSON.parse(STORE.get('ncc.updates')), [other.hw.replace(/^d/, 'e')]: { firmware: '1.4.9', backup: 'unfinished' } };
      STORE.set('ncc.updates', JSON.stringify({ ...stray, [other.hw]: { firmware: '1.4.9', backup: 'unfinished' } }));
      await callU('/api/update/check', {});
      check('the note survives the page being reloaded, never shows for another device, and a note for another firmware is ignored and removed',
        after && after.firmware === 'unfinished' && updOf(other.id).firmware === 'current' && !(other.hw in JSON.parse(STORE.get('ncc.updates'))),
        JSON.stringify([after, updOf(other.id), STORE.get('ncc.updates')]));
      await letGo(other);
      await press(u);
      const done = await ended(u);
      check('Finish the update runs the one pass that remains, ends with done.firmware and clears the note',
        done.said === say('done', 'firmware', { to: '1.4.6' }) && !(u.hw in JSON.parse(STORE.get('ncc.updates') || '{}'))
        && appState(u).join() === '1.4.6,1.4.6', JSON.stringify([done.said, STORE.get('ncc.updates')]));
      STORE.delete('ncc.updates');
      await letGo(u);
      void swap;
    }
    // What is held, Disconnect, another tab, and another
    // device, while an update waits on a device that did not restart.
    {
      const u = await unit({ s: { activateAnswerUnsent: true } }), v = await unit();
      await press(u);
      await until('the update waits for the device', () => (updOf(u.id) || {}).said === say('stops', 'unanswered.firmware', { to: '1.4.6' }), 15000);
      const writes0 = u.sd.ops.writes.length, updates0 = u.sd.ops.updates.length, held = say('holds', 'other', { name: entryU(u.id).name });
      const asks = [['/api/config', { gain: 6 }], ['/api/live', { on: true }], ['/api/contact_check', {}], ['/api/identify', {}],
        ['/api/embeddings', { windows: 1 }], ['/api/head', { slot: 1 }], ['/api/heads/remove', { slot: 1 }],
        ['/api/heads/fetch', { name: 'age' }], ['/api/predictions', { on: true }],
        ['/api/prediction_input', { source: 'natural' }], ['/api/clear_bonds', {}], ['/api/update/start', { what: 'firmware' }]];
      const answers = [];
      for (const [path, body] of asks) answers.push(await callU(path, { ...body, device: u.id }));
      for (const path of ['/api/battery', '/api/boot_info', '/api/model', '/api/registers', '/api/prediction_input', '/api/pipeline_catalog'])
        answers.push(await callU(`${path}?device=${u.id}`));
      answers.push(await callU('/api/run', { name: 'baseline', devices: [u.id], params: {} }));
      // What reaches it meanwhile is the chain's clock check alone, while no
      // file is carried to it.
      await sleep(500);
      const reached = u.sd.ops.writes.slice(writes0).filter(o => o !== 'time_sync').concat(u.sd.ops.updates.slice(updates0));
      check('every request to a device taking an update is refused in its words, and none reaches it',
        answers.every(a => a.status === 409 && a.body === held) && reached.length === 0,
        JSON.stringify([answers.filter(a => a.body !== held), reached]));
      const other = await callU('/api/config', { gain: 6, device: v.id });
      const runV = await callU('/api/run', { name: 'baseline', devices: [v.id], tier: 'basic',
        params: { seconds: 1, note: '', tone_start: 'none', tone_change: 'none', tone_end: 'none' },
        placement: { position: 'CPz', note: '', over: {} } });
      await until('the run on the other device ends', () => !(lastU().runs || []).length, 15000);
      const recorded = (await callU('/api/captures')).body;
      check('with two devices connected, one updating, the other\'s controls and runs work', other.ok && other.body.applied.gain === 6
        && runV.ok && recorded.length === 1, JSON.stringify([other.body.applied, runV.body, recorded.length]).slice(0, 300));
      // Another tab asking for the device is refused.
      const tab = makeBrowserLink(pkg, { ...envU, locks: locksU });
      tab.listen(() => {});
      offered = u.sd.device;
      const elsewhere = await tab.choose().then(() => null, e => e.message);
      offered = null;
      check('another tab that asks for the device is refused in words, and the update goes on',
        elsewhere === say('holds', 'tab', { name: u.sd.device.name }) && updOf(u.id).running, elsewhere);
      // Disconnect closes the link at once, and nothing more is sent.
      const n0 = u.sd.ops.updates.length, h0 = u.sd.heard.length, m0 = msgsU.length;
      const off = await callU('/api/disconnect', { device: u.id });
      await sleep(400);
      check('Disconnect during an update closes the link at once, ends the update with nothing more said, and nothing more is sent',
        off.ok && !u.sd.server.connected && !entryU(u.id) && u.sd.ops.updates.length === n0 && u.sd.heard.length === h0
        && !msgsU.slice(m0).some(m => m.device === u.id && (m.type === 'error' || m.type === 'note')),
        JSON.stringify([off.status, u.sd.server.connected, !!entryU(u.id), u.sd.heard.slice(h0), msgsU.slice(m0).filter(m => m.device === u.id && m.type !== 'data')]));
      clearInterval(u.sd.feeder);
      await letGo(v);
    }
    // The model.
    {
      // The model by its name.
      const same = await unit({ s: { model: MU } });
      const p28 = updatePanel(lastU());
      check('a working model of the offered id reads up to date, by its name and never its id, on firmware older than 1.4.7 too',
        updOf(same.id).model === 'current' && updOf(same.id).model_needs === null && p28.model === say('lines', 'model.current', { model: MU_NAME })
        && p28.weights_hidden && p28.model_note === '' && !JSON.stringify(p28).includes(MU), JSON.stringify(p28));
      await letGo(same);
      // A model's update waits on firmware 1.4.7: on older firmware the
      // model's line shows, no model button shows, the section says so in
      // its place, and a press is refused in the same words, with nothing sent.
      const needs = say('lines', 'model.firmware', { needs: '1.4.7' });
      release('1.4.7');
      for (const [what, s, key] of [['runs another model', {}, 'model.other'], ['refuses the question', { modelWorks: false }, 'model.broken'],
        ['claims no model', { modelWorks: false, claimed: false }, 'model.broken']]) {
        const f = await unit({ idle: true, s, patch: 6 });
        if (s.claimed === false) { f.sd.restart('software'); await until('it is back', () => entryU(f.id) && entryU(f.id).connected, 10000); await callU('/api/update/check', {}); }
        const up = updOf(f.id), pf = updatePanel(lastU()), n0 = f.sd.ops.updates.length;
        const refused = await press(f, 'model');
        check(`a device on firmware 1.4.6 whose model ${what} reads so, shows no model button, says in its place to update the firmware to 1.4.7 or later first, and a press is refused in those words with nothing sent`,
          up.model_needs === '1.4.7' && pf.model === say('lines', key, { model: MU_NAME }) && pf.weights_hidden && pf.model_note === needs
          && refused.status === 409 && refused.body === needs && f.sd.ops.updates.length === n0, JSON.stringify([up.model, up.model_needs, pf, refused]));
        await letGo(f);
      }
      release('1.4.6');
      const u = await unit({ patch: 7 });
      const p = updatePanel(lastU());
      check('another model on firmware 1.4.7 reads as another, with Change the model, by name', p.model === say('lines', 'model.other', { model: MU_NAME })
        && p.weights_text === say('buttons', 'model', { model: MU_NAME }) && !p.weights_hidden && p.model_note === W.notes.model
        && !JSON.stringify(p).includes(MU), JSON.stringify(p));
      // A model change, with another head selected before.
      u.sd.s.active = 1;
      await press(u, 'model');
      const changed = await ended(u);
      check('a model change ends with done.model, and says the built-in head is selected again', changed.said === say('done', 'model', { model: MU_NAME })
        && changed.head_note === true && u.sd.s.model === MU && updatePanel(lastU()).head === W.notes.head, JSON.stringify(changed));
      // A model fetch that fails, the site offering another model
      // than the one the device runs now.
      release('1.4.6', { model: ENCODER });
      updSite.delete('model/mu-171k/weights.imup');
      await callU('/api/update/check', {});
      const n30 = u.sd.ops.updates.length;
      await press(u, 'model');
      const failed = await ended(u);
      check('a model fetch that fails stops with the model untouched', failed.said === say('stops', 'fetch.model', { model: MU_NAME, site: SITE,
        reason: reason('site.status', { status: 404 }) }) && u.sd.ops.updates.length === n30 && u.sd.s.modelWorks, failed.said);
      release('1.4.6', { model: ENCODER });
      // A model change that stops before anything was written.
      updSite.set('model/mu-171k/weights.imup', updateFile('weights', null, { key: 2, model: ENCODER }));
      await press(u, 'model');
      const unchanged = await ended(u);
      check('a model change the device refuses at its first 32 bytes, before anything was written, is said with the device\'s reason and leaves the model as it was',
        unchanged.said === say('stops', 'model.unchanged', { model: MU_NAME, reason: reason('verify.key') }) && u.sd.s.modelWorks, unchanged.said);
      release('1.4.6', { model: ENCODER });
      // A model change that breaks after the device began writing, and Install.
      u.sd.s.dropAt = { target: 'weights', bytes: 5000 };
      await press(u, 'model');
      const broken = await ended(u);
      await linkU.choose(u.id);
      await until('it is back', () => entryU(u.id).connected);
      const p31 = updatePanel(lastU());
      check('a model change that breaks after writing began says the model does not run, and the section offers Install model',
        broken.said === say('stops', 'model.broken', { model: MU_NAME, reason: reason('link') }) && updOf(u.id).model === 'broken'
        && p31.model === W.lines['model.broken'] && p31.weights_text === say('buttons', 'install', { model: MU_NAME }), JSON.stringify([broken.said, p31]));
      await press(u, 'model');
      const installed = await ended(u);
      check('Install ends with done.model', installed.said === say('done', 'model', { model: MU_NAME }) && u.sd.s.modelWorks, installed.said);
      // The model does not run after the restart.
      release('1.4.6', { files: { 'model/mu-171k/weights.imup': updateFile('weights', null, { model: ENCODER }) } });
      u.sd.s.model = 'aaaaaaaaaaaaaaaa';
      await callU('/api/update/check', {});
      await press(u, 'model');
      const notRunning = await ended(u);
      check('a model that does not run after the restart says so, with Install', notRunning.said === say('stops', 'model.restart', { model: MU_NAME }),
        notRunning.said);
      release('1.4.6');
      await letGo(u);
      // No working model on firmware 1.4.7, which says it has no
      // weights, reads broken, with Install model, and Install works. The
      // forms older firmware has are held above, where a model's update
      // waits on the firmware.
      {
        const f = await unit({ idle: true, s: { modelWorks: false }, patch: 7 });
        const line = updOf(f.id).model, pf = updatePanel(lastU());
        await press(f, 'model');
        const done = await ended(f);
        check('a device on firmware 1.4.7 whose model has no weights reads broken, with Install model, and Install works', line === 'broken'
          && pf.weights_text === say('buttons', 'install', { model: MU_NAME }) && !pf.weights_hidden
          && done.said === say('done', 'model', { model: MU_NAME }) && f.sd.s.modelWorks, JSON.stringify([line, pf, done.said]));
        await letGo(f);
      }
      // A stopped Install, and the same press carrying on from the device's count.
      const g = await unit({ idle: true, s: { modelWorks: false }, patch: 7 });
      g.sd.s.dropAt = { target: 'weights', bytes: 5000 };
      const n33 = g.sd.ops.updates.length;
      await press(g, 'model');
      const stopped = await ended(g);
      const heldNow = g.sd.s.update.held.length;
      await linkU.choose(g.id);
      await until('it is back', () => entryU(g.id).connected);
      const starts0 = g.sd.s.starts.length;
      await press(g, 'model');
      const done = await ended(g);
      const resumed = g.sd.s.starts.slice(starts0);
      check('a stopped Install sends no abort, and the same press carries on from the device\'s count',
        stopped.said === say('stops', 'model.broken', { model: MU_NAME, reason: reason('link') }) && !g.sd.ops.updates.slice(n33).includes('abort')
        && resumed[0] >= heldNow && done.said === say('done', 'model', { model: MU_NAME }), JSON.stringify([stopped.said, resumed, heldNow, done.said]));
      await letGo(g);
      /* The Model tab shows only while the device's model runs, as the
         page last read it. A device on firmware 1.4.7 that started with no
         working model claims the model, and none of what it serves, and
         says it has no weights (protocol 1.4, section 33): it has no Model
         tab. Once Install has put the model on it, the tab shows. */
      {
        const n = ++units, id = `upd-${n}`, hw = ('d' + n.toString(16)).padEnd(16, '0');
        const sd = standIn({ id, hw, name: `Unit ${n}`, patch: 7 });
        sd.s.modelWorks = false; sd.start('power on');
        offered = sd.device; await linkU.choose(); offered = null;
        const f = { id, hw, sd };
        await until(`unit ${n} connects`, () => entryU(id) && entryU(id).connected && entryU(id).live);
        await callU('/api/update/check', {});
        const tab = async () => {
          const file = join(scratch, 'model-tab.json');
          writeFileSync(file, JSON.stringify({ scenario: 'operations', statuses: [{ ...lastU(), linked: [entryU(id)] }],
            routes: { '/api/model': (await callU(`/api/model?device=${id}`)).body }, press: [] }));
          return !JSON.parse(execFileSync(process.execPath, [join(HERE, 'page_render.js'), file], { encoding: 'utf8' })).model_col_hidden;
        };
        const claims = entryU(id).caps.claims, before = await tab();
        await press(f, 'model');
        const done = await ended(f);
        await until('the stream is back after the install', () => entryU(id).live);
        const after = await tab();
        check('a device on firmware 1.4.7 that started with no working model claims the model and none of what it serves, has no Model tab, and once Install has put the model on it the tab shows',
          claims.includes('model') && !claims.includes('model_ready') && !claims.includes('heads') && !claims.includes('embeddings')
          && !claims.includes('model_cadence') && updOf(id).installed.model_runs === true && !before && after
          && done.said === say('done', 'model', { model: MU_NAME }), JSON.stringify([claims, before, after, done.said]));
        await letGo(f);
      }
      /* From firmware 1.4.7 the generator behind the synthetic signal is
         installed with the model (section 32.3). A model change that stops
         after the device wrote to its weights leaves the model not
         running, and the stop says recording and streaming from the
         electrodes work as before. The synthetic stream that ran at the
         press cannot start again: the device's refusal is said as a stream
         that cannot start is said when a device connects, in words, and
         choosing the synthetic signal again is refused in the same words. */
      {
        const NO_GENERATOR = 'the generator behind the synthetic signal is installed with the model, and the model on the device '
          + 'does not run. Install the model first';
        const s7 = await unit({ patch: 7 });
        const chosen = await callU('/api/config', { signal_source: 'synthetic', device: s7.id });
        await until('the synthetic stream runs', () => entryU(s7.id).live && s7.sd.s.streaming && s7.sd.s.mode === 3);
        release('1.4.6', { files: { 'model/mu-171k/weights.imup': updateFile('weights', null, { damaged: true }) } });
        await callU('/api/update/check', {});
        const m0 = msgsU.length;
        await press(s7, 'model');
        const broken = await ended(s7);
        const noted = () => msgsU.slice(m0).filter(m => m.type === 'note' && m.device === s7.id).map(m => m.text);
        await until('the stream that cannot start again is said', () => noted().length > 0, 3000);
        const again = await callU('/api/config', { signal_source: 'synthetic', device: s7.id });
        check('a model change that stops after the device wrote to its weights says recording and streaming from the electrodes work as before, the synthetic stream that cannot start again is said in words, and choosing the synthetic signal again is refused in them',
          chosen.ok && broken.said === say('stops', 'model.broken', { model: MU_NAME, reason: reason('verify.hash') })
          && broken.said.includes('Recording and streaming from the electrodes work as before.')
          && JSON.stringify(noted()) === JSON.stringify([`could not start the device's stream: ${NO_GENERATOR}`])
          && !s7.sd.s.streaming && updOf(s7.id).installed.model_runs === false && again.status === 409 && again.body === NO_GENERATOR,
          JSON.stringify([broken.said, noted(), again, updOf(s7.id).installed]));
        release('1.4.6');
        await letGo(s7);
      }
    }
    // An odd latest.json, and a site that cannot be read.
    {
      const u = await unit({ idle: true });
      const odd = [];
      for (const text of ['<html>', JSON.stringify({ firmware: '1.4.6', model: MU }), JSON.stringify({ firmware: '1.4.6', model: { name: MU_NAME } }),
        JSON.stringify({ firmware: '1.4.6', model: { id: MU } }), JSON.stringify({ firmware: ['1.4.6'], model: { name: MU_NAME, id: MU } })]) {
        updSite.set('one/latest.json', enc(text));
        odd.push((await callU('/api/update/check', {})).body);
      }
      check('an odd latest.json, and one whose model is not a name with an id, is said as not read, with no reason, and nothing is offered',
        odd.every(x => Object.keys(x.latest).length === 0 && x.error === say('lines', 'source.unreadable.plain', { site: SITE }))
        && updOf(u.id).latest_error === say('lines', 'source.unreadable.plain', { site: SITE }) && updOf(u.id).firmware === 'plain',
        JSON.stringify([odd, updOf(u.id)]));
      const site = [];
      updSite.delete('one/latest.json'); site.push((await callU('/api/update/check', {})).body);
      release('1.4.6');
      unreachable = true; site.push((await callU('/api/update/check', {})).body); unreachable = false;
      hangs.add('one/latest.json'); site.push((await callU('/api/update/check', {})).body); hangs.clear();
      const words = r => say('lines', 'source.unreadable', { site: SITE, reason: r });
      check('a site that answered an error, could not be reached or never answered is said with its reason, as the program says it',
        JSON.stringify(site.map(x => x.error)) === JSON.stringify([words(reason('site.status', { status: 404 })), words(reason('site.unreachable')),
          words(reason('site.timeout', { seconds: 1 }))]) && site.every(x => Object.keys(x.latest).length === 0), JSON.stringify(site));
      await callU('/api/update/check', {});
      await letGo(u);
    }
    // Firmware by device: a One on hardware 1.1.7 in the folder the list
    // names, here not `one`, and its update fetching from that folder alone.
    {
      release('1.4.6', { device: 'one-b' });
      const f0 = updFetched.length;
      const u = await unit({ idle: true });
      const up = updOf(u.id);
      await press(u);
      const done = await ended(u);
      const paths = updFetched.slice(f0).map(x => x.replace(/^https:\/\/updates\.example\/release\//, ''));
      check('a One on hardware 1.1.7 is offered firmware from the folder the site\'s list names, and its update fetches from that folder alone',
        up.offered === true && up.firmware === 'available' && done.said === say('done', 'firmware', { to: '1.4.6' }) && appState(u).join() === '1.4.6,1.4.6'
        && paths.slice(0, 2).join() === 'devices.json,one-b/latest.json' && !paths.some(p => p.startsWith('one/'))
        && ['one-b/fw/1-4-6/app-a.imup', 'one-b/fw/1-4-6/app-b.imup'].every(p => paths.includes(p)), JSON.stringify([up.offered, done.said, paths]));
      await letGo(u);
    }
    // A press while what the device's folder offers is still being read, as
    // it is when the device has just connected, and one once that read did
    // not succeed.
    {
      release('1.4.6', { device: 'one-c' });
      const before = (await callU('/api/update/check', {})).body;
      hangs.add('one-c/latest.json');
      const u = await unit({ idle: true, check: false });
      await until('what the folder offers is being read', () => updFetched.includes('https://updates.example/release/one-c/latest.json'));
      const n0 = u.sd.ops.updates.length;
      const reading = await press(u), up = updOf(u.id);
      await until('the read did not succeed', () => updOf(u.id) && updOf(u.id).latest_error);
      const failed = await press(u);
      hangs.clear();
      check('a press while what the site offers is being read is refused in the words the Update section shows meanwhile, and one once that read did not succeed in the words that say it could not be read, with nothing sent',
        Object.keys(before.latest).length === 0 && up.latest === null && up.latest_error === null
        && reading.status === 409 && reading.body === say('lines', 'source.reading', { site: SITE })
        && failed.status === 409 && failed.body === say('lines', 'source.unreadable.plain', { site: SITE })
        && u.sd.ops.updates.length === n0, JSON.stringify([before, up, reading, failed]));
      await letGo(u);
    }
    // Another hardware version, and none: the firmware, the sentence,
    // Check again, which reads the list once more, and no button that
    // updates, and a press refused in those words, with nothing sent.
    for (const [what, hardware] of [['on hardware 1.1.5', '010105'], ['that reports no hardware version', null]]) {
      release('1.4.6', { heads: true });
      const f0 = updFetched.length;
      const u = await unit({ idle: true, hardware, s: { model: MU } });
      const f1 = updFetched.length;
      await callU('/api/update/check', {});
      const again = updFetched.slice(f1).map(x => x.replace(/^https:\/\/updates\.example\/release\//, ''));
      const up = updOf(u.id), panel = updatePanel(lastU()), n0 = u.sd.ops.updates.length;
      const refused = [await press(u), await press(u, 'model')];
      const paths = [...new Set(updFetched.slice(f0).map(x => x.replace(/^https:\/\/updates\.example\/release\//, '')))];
      check(`a device ${what} reads its firmware and that no update is offered for it, with Check again, which reads the list once more, and no button that updates, and a press is refused in those words with nothing fetched past the list and nothing sent`,
        up.offered === false && up.latest === null && up.latest_error === null && up.firmware === 'plain' && up.model === null && up.heads.length === 0
        && panel.now === say('lines', 'firmware.plain', { now: '1.4.5' }) && panel.source.text === W.lines['none.offered'] && !/warn/.test(panel.source.className)
        && panel.app_hidden && panel.weights_hidden && panel.model_hidden
        && !panel.check_hidden && !panel.check_disabled && panel.check_text === W.buttons.check && again.join() === 'devices.json'
        && refused.every(r => r.status === 409 && r.body === W.lines['none.offered']) && u.sd.ops.updates.length === n0 && paths.join() === 'devices.json',
        JSON.stringify([up, panel.source.text, panel.check_hidden, panel.check_text, again, refused, paths]));
      await letGo(u);
    }
    release('1.4.6');
    // A list of devices that cannot be read, and an entry that does not count beside one that does.
    {
      const u = await unit({ idle: true });
      const good = updSite.get('devices.json'), said = [];
      const answer = async () => {
        const r = (await callU('/api/update/check', {})).body, up = updOf(u.id), refused = await press(u);
        said.push({ error: r.error, devices: r.devices, latest: r.latest, up, refused });
      };
      updSite.delete('devices.json'); await answer();
      updSite.set('devices.json', good); hangs.add('devices.json'); await answer(); hangs.clear();
      for (const odd of [enc('<html>'), devicesJson([['IntoMind One', 'One', ['1.1.7']], ['IntoMind One', 'one', ['1.1']]]), enc(JSON.stringify({ devices: [] }))]) {
        updSite.set('devices.json', odd); await answer();
      }
      updSite.set('devices.json', good); unreachable = true; await answer(); unreachable = false;
      const words = r => say('lines', 'source.unreadable', { site: SITE, reason: r }), plain = say('lines', 'source.unreadable.plain', { site: SITE });
      check('a list of devices that cannot be reached, answers an error, gives no answer in time, cannot be read or holds no entry that counts is said as the program says it, nothing is offered, and a press is refused until Check again reads it',
        JSON.stringify(said.map(x => x.error)) === JSON.stringify([words(reason('site.status', { status: 404 })), words(reason('site.timeout', { seconds: 1 })),
          plain, plain, plain, words(reason('site.unreachable'))])
        && said.every(x => x.devices === null && Object.keys(x.latest).length === 0 && x.up.latest_error === x.error && x.up.offered === null
          && x.up.firmware === 'plain' && x.refused.status === 409 && x.refused.body === plain),
        JSON.stringify(said.map(x => [x.error, x.up.offered, x.refused.body])));
      const passed = [{ name: 1, folder: 'x', hardware: ['1.1.7'] }, { name: 'X', folder: 'x/y', hardware: ['1.1.7'] }, { name: 'X', folder: 'x', hardware: '1.1.7' },
        { name: 'X', folder: 'x', hardware: [1, 1, 7] }, { folder: 'x', hardware: ['1.1.7'] }, 'one', null];
      updSite.set('devices.json', enc(JSON.stringify({ devices: [...passed, { name: 'IntoMind One', folder: 'one', hardware: ['1.1.7'] }] })));
      const back = (await callU('/api/update/check', {})).body;
      check('an entry that does not count is passed over beside one that does, as the program passes it over',
        JSON.stringify(back) === JSON.stringify({ devices: [{ name: 'IntoMind One', folder: 'one', hardware: ['1.1.7'] }],
          latest: { one: { firmware: '1.4.6', model: { name: MU_NAME, id: MU } } }, error: null })
        && updOf(u.id).offered === true && updOf(u.id).firmware === 'available', JSON.stringify([back, updOf(u.id)]));
      release('1.4.6');
      await letGo(u);
    }
    // Heads from the site.
    {
      release('1.4.6', { heads: true });
      const f0 = updFetched.length;
      const u = await unit({ idle: true, s: { model: MU } });
      await until('the heads are read', () => (updOf(u.id).heads || []).length === 2);
      const v = await unit({ idle: true });
      const read = updFetched.slice(f0).filter(x => /heads\.json$/.test(x)).length;
      check('the heads the site lists show for a device that runs their model, read as it connects, and none for one that runs another',
        JSON.stringify(updOf(u.id).heads) === JSON.stringify(HEADS) && updOf(u.id).latest_error === null && updOf(v.id).heads.length === 0
        && updOf(v.id).model === 'other' && read >= 1, JSON.stringify([updOf(u.id).heads, updOf(v.id).heads, read]));
      await letGo(v);
      const sex = await callU('/api/heads/fetch', { device: u.id, name: 'sex' });
      check('a head is fetched on a press, byte for byte, with its name, what it gives and its file', sex.ok && sex.body.name === 'sex'
        && sex.body.gives === 'a score, higher for female' && sex.body.file === 'sex.imh' && sex.body.head === P.toHex(updSite.get('model/mu-171k/head/sex.imh'))
        && updFetched[updFetched.length - 1].endsWith('model/mu-171k/head/sex.imh'), JSON.stringify(sex.body).slice(0, 200));
      // It goes into the slot chosen, empty or replacing, as a head file of the person's own goes.
      const into2 = await callU('/api/heads/upload', { device: u.id, head: sex.body.head, slot: 2, select: true });
      const age = await callU('/api/heads/fetch', { device: u.id, name: 'age' });
      const into1 = await callU('/api/heads/upload', { device: u.id, head: age.body.head, slot: 1 });
      const own = await callU('/api/heads/upload', { device: u.id, head: P.toHex(updSite.get('model/mu-171k/head/age.imh')), slot: 3 });
      const slot = (r, k) => r.ok && r.body.heads.find(x => x.slot === k);
      check('a head from the site goes into the slot chosen, empty or replacing what it held, selected when asked, and the same file of the person\'s own goes in alike',
        slot(into2, 2).name === 'sex' && into2.body.active_head === 2 && slot(into1, 1).name === 'age' && P.toHex(u.sd.s.heads.get(1).bytes) === age.body.head
        && slot(own, 3).name === 'age' && slot(own, 3).head_id === slot(into1, 1).head_id,
        JSON.stringify([into2.body, into1.body, own.body]).slice(0, 400));
      // A head that does not fit the device's model, whichever way it came.
      updSite.set('model/mu-171k/head/age.imh', headFile('age', 64));
      const narrow = await callU('/api/heads/fetch', { device: u.id, name: 'age' });
      const fromSite = await callU('/api/heads/upload', { device: u.id, head: narrow.body.head, slot: 4 });
      const fromFile = await callU('/api/heads/upload', { device: u.id, head: P.toHex(headFile('age', 64)), slot: 4 });
      check('a head that does not fit the device\'s model is refused at the upload by the same check, whichever way it came',
        fromSite.status === 409 && fromSite.body === fromFile.body && fromSite.body === 'this head takes an embedding of 64 and the device\'s model produces 96'
        && !u.sd.s.heads.has(4), JSON.stringify([fromSite, fromFile]));
      release('1.4.6', { heads: true });
      // One that cannot be fetched.
      const fails = [];
      updSite.delete('model/mu-171k/head/age.imh'); fails.push(await callU('/api/heads/fetch', { device: u.id, name: 'age' }));
      release('1.4.6', { heads: true });
      hangs.add('model/mu-171k/head/age.imh'); fails.push(await callU('/api/heads/fetch', { device: u.id, name: 'age' })); hangs.clear();
      fails.push(await callU('/api/heads/fetch', { device: u.id, name: 'eyes' }));
      unreachable = true; fails.push(await callU('/api/heads/fetch', { device: u.id, name: 'age' })); unreachable = false;
      const fetchSaid = (n, r) => r ? say('heads', 'fetch', { name: n, site: SITE, reason: r }) : say('heads', 'fetch.plain', { name: n, site: SITE });
      check('a head that cannot be fetched is said with its reason, an error the site answered, no answer in time or a site that cannot be reached, and one the site does not offer the device with none',
        JSON.stringify(fails.map(f => [f.status, f.body])) === JSON.stringify([[409, fetchSaid('age', reason('site.status', { status: 404 }))],
          [409, fetchSaid('age', reason('site.timeout', { seconds: 1 }))], [409, fetchSaid('eyes')], [409, fetchSaid('age', reason('site.unreachable'))]]),
        JSON.stringify(fails.map(f => f.body)));
      // A list with an entry that does not count, and no list.
      const passed = [{ name: 'a', gives: 'b', file: 'a.imh.imh' }, { name: 'a', gives: 'b', file: '../a.imh' }, { name: 'a', gives: 'b', file: 'a.bin' },
        { name: 'a', gives: 3, file: 'a.imh' }, { gives: 'b', file: 'a.imh' }, 'age.imh'];
      updSite.set('model/mu-171k/heads.json', headsJson([...passed, HEADS[0]]));
      await callU('/api/update/check', {});
      const some = updOf(u.id).heads;
      updSite.delete('model/mu-171k/heads.json');
      await callU('/api/update/check', {});
      const noList = await callU('/api/heads/fetch', { device: u.id, name: 'age' });
      check('an entry of the list of heads that does not count is passed over beside one that does, and a model with no list offers none and says nothing',
        JSON.stringify(some) === JSON.stringify([HEADS[0]]) && updOf(u.id).heads.length === 0 && updOf(u.id).latest_error === null
        && updOf(u.id).firmware === 'available' && noList.status === 409 && noList.body === fetchSaid('age'), JSON.stringify([some, updOf(u.id), noList.body]));
      await letGo(u);
      // A model change reads the heads of the model it installed.
      release('1.4.6', { heads: true });
      const g = await unit({ idle: true, patch: 7 });
      const before = updOf(g.id).heads.length;
      await press(g, 'model');
      const done = await ended(g);
      check('a device that ran another model is offered no heads, and once a model change installs the model the site offers, its heads are offered',
        before === 0 && done.said === say('done', 'model', { model: MU_NAME }) && JSON.stringify(updOf(g.id).heads) === JSON.stringify(HEADS),
        JSON.stringify([before, done.said, updOf(g.id).heads]));
      await letGo(g);
      release('1.4.6');
    }
    /* After a restart, boot information that cannot be read is judged by
       the firmware the device reports: the new one, and the backup copy is
       not finished; the old one, and the update stopped while it was sent.
       Each stop is said once as an error. */
    for (const [s, key, args] of [[{}, 'unfinished', { to: '1.4.6' }], [{ ignoresMark: true }, 'send.first', { to: '1.4.6', was: '1.4.5' }]]) {
      const u = await unit({ idle: true, s: { ...s, fromStart: { silent: new Set(['get_boot_info']) } } });
      const e0 = msgsU.length;
      await press(u);
      const done = await ended(u);
      const want = say('stops', key, { ...args, reason: reason('stalled') });
      const errors = msgsU.slice(e0).filter(m => m.type === 'error' && m.device === u.id).map(m => m.text);
      check(`boot information that cannot be read after the restart, the device reporting firmware ${key === 'unfinished' ? 'it was sent' : 'it ran before'}, says ${key}`,
        done.said === want && JSON.stringify(errors) === JSON.stringify([want]), JSON.stringify([done.said, errors]));
      u.sd.s.silent.clear(); u.sd.s.fromStart = {};
      await letGo(u);
    }
    /* Boot information that cannot be read, at the press and after a
       restart, stops the update with what the failure was: no answer is
       the device having stopped answering, a refusal its status's reason,
       busy while the device streams or otherwise, and a link that drops
       the link. */
    for (const [kind, atPress, after] of [['silent', 'stalled', 'stalled'], ['busy', 'device.streaming', 'device.busy'], ['drops', 'link', 'link']]) {
      const u = await unit({ s: { [kind]: new Set(['get_boot_info']) } });
      await press(u);
      const pressed = await ended(u);
      u.sd.s[kind].clear();
      await letGo(u);
      const v = await unit({ idle: true, s: { fromStart: { [kind]: new Set(['get_boot_info']) } } });
      await press(v);
      const restarted = await ended(v);
      v.sd.s[kind].clear(); v.sd.s.fromStart = {};
      await letGo(v);
      check(`boot information that cannot be read because ${kind === 'silent' ? 'no answer came' : kind === 'busy' ? 'the device refused it busy' : 'the link dropped'} says so at the press and after a restart`,
        pressed.said === say('stops', 'send.first', { to: '1.4.6', was: '1.4.5', reason: reason(atPress) })
        && restarted.said === say('stops', 'unfinished', { to: '1.4.6', reason: reason(after) }), JSON.stringify([pressed.said, restarted.said]));
    }
    /* A question about the model that gets no answer leaves the model
       unknown: no model line, no model button, nothing said of it, and
       Check again asks again. One the device refuses is a model that does
       not run. */
    {
      const u = await unit({ idle: true, patch: 7, s: { model: MU, silent: new Set(['get_model_info']) } });
      const unknown = updOf(u.id), panel = updatePanel(lastU());
      u.sd.s.silent.clear();
      const asked0 = u.sd.ops.writes.filter(o => o === 'get_model_info').length;
      await callU('/api/update/check', {});
      const known = updOf(u.id), askedAgain = u.sd.ops.writes.filter(o => o === 'get_model_info').length > asked0;
      check('a question about the model that gets no answer leaves it unknown, with no line, no button and nothing said, and Check again asks again',
        unknown.model === null && unknown.installed.model_runs === null && panel.model_hidden && panel.weights_hidden && panel.model_note === ''
        && askedAgain && known.model === 'current', JSON.stringify([unknown.model, unknown.installed, panel, known.model]));
      await letGo(u);
      const v = await unit({ idle: true, patch: 7, s: { refuses: new Set(['get_model_info']) } });
      check('a question about the model the device refuses reads as a model that does not run',
        updOf(v.id).model === 'broken' && updOf(v.id).installed.model_runs === false, JSON.stringify(updOf(v.id)));
      v.sd.s.refuses.clear();
      await letGo(v);
    }
    /* The firmware a model's update waits on is named only where the site
       offers this device a firmware of at least that version, and a press
       for the model is refused in the same words, or saying no update is
       offered where the site offers no such firmware, with nothing sent. */
    {
      const u = await unit({ idle: true, s: { model: '0102030405060708' } });
      const alone = updatePanel(lastU()), n0 = u.sd.ops.updates.length;
      const refusedAlone = await press(u, 'model');
      release('1.4.7');
      await callU('/api/update/check', {});
      const offered = updatePanel(lastU());
      const refusedOffered = await press(u, 'model');
      check('with no firmware 1.4.7 offered the model\'s line shows alone, with no button and nothing said of firmware, and with it offered the section says to update the firmware first',
        alone.model === say('lines', 'model.other', { model: MU_NAME }) && alone.weights_hidden && alone.model_note === ''
        && offered.weights_hidden && offered.model_note === say('lines', 'model.firmware', { needs: '1.4.7' }), JSON.stringify([alone, offered]));
      check('a press for the model on firmware older than 1.4.7 is refused saying no update is offered where the site offers no firmware 1.4.7, and saying to update the firmware first where it does, with nothing sent',
        refusedAlone.status === 409 && refusedAlone.body === W.lines['none.offered']
        && refusedOffered.status === 409 && refusedOffered.body === say('lines', 'model.firmware', { needs: '1.4.7' })
        && u.sd.ops.updates.length === n0, JSON.stringify([refusedAlone, refusedOffered, u.sd.ops.updates.slice(n0)]));
      release('1.4.6');
      await letGo(u);
    }
    /* An answer that does not come is the
       device having stopped answering, and an error the flow does not
       expect, such as a write the browser refuses, is said with the reason
       unknown. */
    for (const [s, key, what] of [[{ checksSilent: true }, 'stalled', 'a device that leaves its progress checks unanswered'],
        [{ refusedWrites: new Set([P.UPDATE_DATA]) }, 'unknown', 'a write the browser refuses']]) {
      const u = await unit({ idle: true, s });
      await press(u);
      const done = await ended(u, 45000);
      const want = say('stops', 'send.first', { to: '1.4.6', was: '1.4.5', reason: reason(key) });
      check(`${what} in the first pass stops the update with the reason ${key === 'stalled' ? 'that the device stopped answering' : 'not known'}`,
        done.said === want, done.said);
      u.sd.s.checksSilent = false; u.sd.s.refusedWrites = new Set();
      await letGo(u);
    }
    /* What the site offers, read again at the press, leaves nothing
       to update: the device's own firmware or an older one, and the model
       it runs. The update ends with nothing sent and nothing said, and the
       section shows what is true. */
    const endsQuietly = async u => {
      await until('the update ends', () => { const x = updOf(u.id); return x && !x.running; });
      return updOf(u.id);
    };
    for (const [later, line] of [['1.4.5', 'current'], ['1.4.4', 'newer']]) {
      const u = await unit({ idle: true });
      const before = updOf(u.id).firmware;
      release(later);
      const n0 = u.sd.ops.updates.length, e0 = msgsU.length;
      const pressed = await press(u);
      const up = await endsQuietly(u);
      check(`firmware ${later} offered at the press to a device on 1.4.5, after 1.4.6 at the connect, ends the update with nothing sent or said, and the section reads the firmware ${line}`,
        before === 'available' && pressed.ok && !up.said && up.firmware === line && u.sd.ops.updates.length === n0
        && !msgsU.slice(e0).some(m => m.type === 'error' && m.device === u.id), JSON.stringify([before, pressed.status, up]));
      release('1.4.6');
      await letGo(u);
    }
    {
      const u = await unit({ idle: true, patch: 7 });
      const before = updOf(u.id).model;
      release('1.4.6', { model: ENCODER });
      const n0 = u.sd.ops.updates.length;
      const pressed = await press(u, 'model');
      const up = await endsQuietly(u);
      check('the model the device runs offered at the press, after another at the connect, ends the update with nothing sent or said, and the section reads the model up to date',
        before === 'other' && pressed.ok && !up.said && up.model === 'current' && u.sd.ops.updates.length === n0, JSON.stringify([before, pressed.status, up]));
      release('1.4.6');
      await letGo(u);
    }
    /* The settings' Apply sends what a person changed, a box whose value
       is not the one the page drew it with, and nothing else, on firmware
       1.4.6 and 1.4.7 alike. While contact detection is on the device
       samples at gain 1 and says so (protocol 1.4, section 28.2), so the
       page draws 1 in the gain box: contact detection turned on with Apply
       and then off with Apply sends the device no gain, and leaves it at
       the gain it had, 24. One box changed sends that one setting, and
       Apply with nothing changed sends nothing and says nothing. */
    for (const patch of [6, 7]) {
      const u = await unit({ idle: true, patch });
      const writes0 = u.sd.ops.writes.length, gainNow = () => P.GAIN_BY_CODE[u.sd.s.gainCode];
      const apply = async picks => {
        const a = applyPress({ ...lastU(), linked: [entryU(u.id)] }, picks);
        for (const body of a.sent) await callU('/api/config', { ...body, device: u.id });
        return { ...a, sent: a.sent.map(({ device, ...rest }) => rest), devices: a.sent.map(b => b.device) };
      };
      const before = entryU(u.id).actual.gain;
      const on = await apply({ leadoff: 'true' });
      const during = entryU(u.id).actual.gain;
      const off = await apply({ leadoff: 'false' });
      check(`on firmware 1.4.${patch}, contact detection turned on with the settings' Apply and then off with Apply sends contact detection alone each time, sends the device no gain, and leaves it at gain 24, where the page drew gain 1 while detection was on`,
        before === 24 && during === 1 && JSON.stringify(on.sent) === '[{"leadoff":true}]' && JSON.stringify(off.sent) === '[{"leadoff":false}]'
        && [...on.devices, ...off.devices].every(x => x === u.id) && !u.sd.ops.writes.slice(writes0).includes('set_gain')
        && gainNow() === 24 && entryU(u.id).actual.gain === 24,
        JSON.stringify([before, during, on, off, u.sd.ops.writes.slice(writes0).filter(o => o !== 'time_sync'), gainNow(), entryU(u.id).actual.gain]));
      const one = await apply({ gain: '6' });
      check(`on firmware 1.4.${patch}, one box changed with the settings' Apply sends that one setting`,
        JSON.stringify(one.sent) === '[{"gain":6}]' && gainNow() === 6 && entryU(u.id).actual.gain === 6, JSON.stringify([one, gainNow()]));
      const w0 = u.sd.ops.writes.length;
      const none = await apply({});
      check(`on firmware 1.4.${patch}, the settings' Apply with nothing changed sends nothing to the device and says nothing`,
        none.boxes.length >= 4 && none.sent.length === 0 && none.error === '' && none.logged.length === 0 && none.notices.length === 0
        && u.sd.ops.writes.slice(w0).every(o => o === 'time_sync'), JSON.stringify([none, u.sd.ops.writes.slice(w0)]));
      await letGo(u);
    }
    /* A note the device contradicts is dropped (protocol 1.4, section 34).
       A device on firmware 1.4.7 that connects with no update of it
       running, with a note that its backup copy does not hold 1.4.7 yet,
       is asked for its boot information once. Where the copy it does not
       run ran, confirmed itself and holds 1.4.7, the note is removed and
       the section reads up to date. Where that copy holds the older
       firmware, or the device does not answer or refuses, the note stays
       and the section reads the update not finished, with Finish the
       update. A device on 1.4.6 with a note keeps it and is sent what it
       is sent with none, and a device with no note is not asked of its
       copies and never called unfinished from them. */
    {
      release('1.4.7');
      const note = (hw, firmware) => STORE.set('ncc.updates', JSON.stringify({ [hw]: { firmware, backup: 'unfinished' } }));
      const noted = hw => hw in JSON.parse(STORE.get('ncc.updates') || '{}');
      const boots = u => u.sd.ops.writes.filter(o => o === 'get_boot_info').length;
      const older = { copies: [{ version: [1, 4, 7], counter: 4 }, { version: [1, 4, 6], counter: 4 }] };
      note('b1e1000000000000', '1.4.7');
      const a = await unit({ patch: 7, hw: 'b1e1000000000000' });
      const panelA = updatePanel(lastU());
      check('a device on firmware 1.4.7 whose copy it does not run ran, confirmed itself and holds 1.4.7, with a note left over that it does not, is asked for its boot information once as it connects, the note is removed, and the section reads up to date with no firmware button',
        !noted(a.hw) && boots(a) === 1 && updOf(a.id).firmware === 'current' && updOf(a.id).unfinished === false
        && panelA.now === say('lines', 'firmware.current', { to: '1.4.7' }) && panelA.app_hidden,
        JSON.stringify([STORE.get('ncc.updates'), boots(a), updOf(a.id), panelA]));
      await letGo(a);
      for (const [hw, s, what] of [['b2e1000000000000', older, 'whose copy it does not run holds 1.4.6'],
        ['b3e1000000000000', { silent: new Set(['get_boot_info']) }, 'that does not answer for its boot information'],
        ['b4e1000000000000', { refuses: new Set(['get_boot_info']) }, 'that refuses its boot information']]) {
        note(hw, '1.4.7');
        const u = await unit({ patch: 7, hw, s });
        const panel = updatePanel(lastU());
        check(`a device on firmware 1.4.7 ${what}, with a note that its backup copy does not hold 1.4.7, is asked once, keeps the note, and reads the update not finished with Finish the update`,
          noted(hw) && boots(u) === 1 && updOf(u.id).firmware === 'unfinished' && panel.now === say('lines', 'firmware.unfinished', { to: '1.4.7' })
          && panel.app_text === say('buttons', 'finish') && !panel.app_hidden, JSON.stringify([STORE.get('ncc.updates'), boots(u), updOf(u.id), panel]));
        STORE.delete('ncc.updates');
        u.sd.s.silent.clear(); u.sd.s.refuses.clear();
        await letGo(u);
      }
      const without = await unit({ patch: 6, hw: 'b5e1000000000000' });
      const today = without.sd.ops.writes.filter(o => o !== 'time_sync');
      await letGo(without);
      note('b6e1000000000000', '1.4.6');
      const six = await unit({ patch: 6, hw: 'b6e1000000000000' });
      const sent = six.sd.ops.writes.filter(o => o !== 'time_sync');
      check('a device on firmware 1.4.6 with a note that its backup copy does not hold 1.4.6 keeps the note, its section saying so, and is sent what such a device is sent with no note',
        noted(six.hw) && updOf(six.id).unfinished === true && boots(six) === 0 && JSON.stringify(sent) === JSON.stringify(today),
        JSON.stringify([STORE.get('ncc.updates'), updOf(six.id), today, sent]));
      STORE.delete('ncc.updates');
      await letGo(six);
      const bare = await unit({ patch: 7, hw: 'b7e1000000000000', s: older });
      check('a device on firmware 1.4.7 with no note is not asked for its boot information, and reads up to date though the copy it does not run holds 1.4.6',
        boots(bare) === 0 && updOf(bare.id).firmware === 'current' && updOf(bare.id).unfinished === false && STORE.size === 0,
        JSON.stringify([boots(bare), updOf(bare.id)]));
      await letGo(bare);
      release('1.4.6');
    }
    /* The stand-in on firmware 1.4.7 answers its boot information as
       section 34 says, through an update: before it, the copy it does not
       run ran and confirmed itself holding the firmware it runs; from the
       first byte an update writes to that copy until the device next
       starts, being written, with 0.0.0; after each restart the copy it
       left, which ran and confirmed itself, with what that copy holds. A
       copy it gave up on its trial is refused, with the version it holds,
       at that start and at the next, and a copy an update wrote part of
       and never put in force holds no image it would start, with 0.0.0,
       once the device next starts. */
    {
      release('1.4.8');
      const otherOf = u => { const b = P.decodeBootInfo(u.sd.bootAnswer()); return JSON.stringify([b.otherState, b.otherVersion]); };
      const startsAgain = async u => {
        const c0 = u.sd.s.boot.bootCount;
        u.sd.switchOffAndOn();
        await until('it has started again', () => u.sd.s.on && u.sd.s.boot.bootCount > c0, 5000);
      };
      const backAgain = u => until('it is connected again', () => entryU(u.id) && entryU(u.id).connected && !entryU(u.id).update.running, 15000);
      const u = await unit({ idle: true, patch: 7 });
      const trail = [otherOf(u)];
      const sampler = setInterval(() => { const x = otherOf(u); if (x !== trail[trail.length - 1]) trail.push(x); }, 2);
      await press(u);
      const done = await ended(u);
      clearInterval(sampler);
      check('a stand-in on firmware 1.4.7 says of the copy it does not run, through an update to 1.4.8, what section 34 says: confirmed with 1.4.7, being written with 0.0.0, after the first restart confirmed with 1.4.7, being written again, and after the second restart confirmed with 1.4.8',
        done.said === say('done', 'firmware', { to: '1.4.8' })
        && JSON.stringify(trail) === JSON.stringify(['[3,"1.4.7"]', '[5,"0.0.0"]', '[3,"1.4.7"]', '[5,"0.0.0"]', '[3,"1.4.8"]']),
        JSON.stringify([done.said, trail]));
      await letGo(u);
      const r = await unit({ idle: true, patch: 7, s: { newCopyCrashes: true } });
      await press(r);
      const back = await ended(r);
      const atBack = otherOf(r);
      await startsAgain(r);
      check('a stand-in on firmware 1.4.7 that gave up the new copy on its trial says that copy is refused, with the version it holds, at that start and at the next',
        back.said === say('stops', 'back.first', { to: '1.4.8', was: '1.4.7' }) && atBack === '[4,"1.4.8"]' && otherOf(r) === '[4,"1.4.8"]',
        JSON.stringify([back.said, atBack, otherOf(r)]));
      r.sd.s.newCopyCrashes = false;
      await backAgain(r);
      await letGo(r);
      const h = await unit({ idle: true, patch: 7 });
      h.sd.hold('app', updateFile('app', 1, { version: [1, 4, 8] }), 5000);
      const holding = otherOf(h);
      await startsAgain(h);
      check('a stand-in on firmware 1.4.7 holding part of an update in the copy it does not run says that copy is being written, with 0.0.0, until it next starts, and then that it holds no image it would start, with 0.0.0',
        holding === '[5,"0.0.0"]' && otherOf(h) === '[0,"0.0.0"]', JSON.stringify([holding, otherOf(h)]));
      await backAgain(h);
      await letGo(h);
      release('1.4.6');
    }
    /* The browser here holds a device's subscriptions as Chrome does: a
       device switched off and on outside an update is heard again, as the
       page subscribes again on the new link, and streams. */
    {
      const u = await unit();
      u.sd.switchOffAndOn();
      await until('it is off', () => !entryU(u.id).connected);
      await until('it is heard again and streams', () => entryU(u.id) && entryU(u.id).connected && entryU(u.id).live, 15000);
      const m0 = msgsU.length;
      await until('samples arrive after it came back', () => msgsU.slice(m0).some(m => m.type === 'data' && m.device === u.id), 5000);
      check('a device switched off and on outside an update is heard again, every subscription on the new link, and streams',
        u.sd.heardNow() && msgsU.slice(m0).some(m => m.type === 'data' && m.device === u.id), JSON.stringify(entryU(u.id).state));
      await letGo(u);
    }
    asked = askedBefore;
    pkg.DaisyChain.prototype.resyncLoop = chainLoop;
  }

  /* Where the device sits: this hardware has a wiring preset, so the page asks. */
  const wiring = status().caps.wiring;
  check('the device\'s wiring is the library\'s preset for its hardware, every electrode at one locus',
    wiring && wiring.one_locus === true && wiring.layout.key === 'one-locus-4' && wiring.layout.slots.length === 5, JSON.stringify(wiring).slice(0, 160));
  const pos = (await call('/api/positions')).body;
  check('the positions are the whole 10-10 system in head order, then other',
    pos.positions.length === 78 && pos.positions[0].key === 'Nz' && pos.positions[77].key === 'other' && pos.regions.length === pkg.placement.REGIONS.size,
    `${pos.positions.length} positions, first ${pos.positions[0] && pos.positions[0].key}`);
  const under = await call('/api/regions/CPz');
  check('what is under a position comes from the library, as measured', under.ok && under.body.length === 4 && under.body[0].human === 'postcentral gyrus'
    && under.body[0].share === 62.5 && under.body.every(r => r.derived === true), JSON.stringify(under.body).slice(0, 160));
  const nowhere = await call('/api/regions/Zz');
  check('a position that does not exist is refused in the program\'s plain sentence, naming the other names of places on the head in words',
    !nowhere.ok && nowhere.status === 400
    && nowhere.body === '"Zz" is not a position. There are 78 on offer, the 10-10 codes and "other" for anywhere else, its place written in the note, '
      + 'and the list of where the device sits offers every one. The 32 names of places on the head, such as top-of-head and nape, are accepted as well.', nowhere.body);
  const BASELINE = { name: 'baseline', params: { seconds: 1, note: '', tone_start: 'none', tone_change: 'none', tone_end: 'none' }, tier: 'basic' };
  const unplaced = await call('/api/run', BASELINE);
  check('a run without a position is refused, and says what to do', !unplaced.ok && unplaced.status === 409
    && unplaced.body === 'choose where the device sits first: every recording from it says where it was', unplaced.body);
  await until('the live view is back after the refusal', () => status().live && !status().running);

  /* The choices both the program and this page are held to (tests/test_placement.py). */
  const SLOTS = wiring.layout.slots.map(s => s.key);
  const CHOICES = {
    cpz: { position: 'CPz', note: '', over: {} },
    other: { position: 'other', note: 'the left forearm\n\nheld on with a strap', over: {} },
    named: { position: 'CPz', note: 'regions named by hand', over: Object.fromEntries(SLOTS.map(k => [k, ['superior-parietal-lobule', 'precuneus-cortex']])) },
  };
  async function record(choice) {
    const from = messages.length;
    const r = await call('/api/run', { ...BASELINE, placement: choice });
    await until('the run finishes', () => after(from, 'done').length > 0 || after(from, 'error').length > 0, 15000);
    const done = after(from, 'done')[0];
    const lbl = done && done.labels[0];
    const meta = lbl && await (await (await (await root.getDirectoryHandle('captures')).getFileHandle(lbl + '.meta.json')).getFile()).arrayBuffer();
    return { r, from, done, label: lbl, text: meta ? new TextDecoder().decode(meta) : null };
  }
  /* One of a recording's files kept here, as text, or null. */
  const read = async name => { try { return new TextDecoder().decode(await (await (await (await root.getDirectoryHandle('captures')).getFileHandle(name)).getFile()).arrayBuffer()); } catch { return null; } };
  const manifest = async label => JSON.parse(await read(label + '.meta.json'));

  /* A recording, kept in this browser. */
  const placedRun = await record(CHOICES.cpz);
  const run = placedRun.r, r0 = placedRun.from;
  check('a run starts and says what it recorded the instrument at', run.ok && run.body.ok && run.body.cfg.gain === 12, JSON.stringify(run.body).slice(0, 200));
  await until('the run finishes', () => after(r0, 'done').length > 0 || after(r0, 'error').length > 0, 15000);
  const done = after(r0, 'done')[0], saved = after(r0, 'saved')[0];
  check('the run is done, with no error', done && !after(r0, 'error').length, JSON.stringify(after(r0, 'error')));
  check('the saved message names the recording and carries no files', saved && saved.label === done.labels[0] && !('recording' in saved) && saved.meta.n > 0);
  const label = done.labels[0];
  const kept = [...(await root.getDirectoryHandle('captures')).items.keys()];
  check('its files are kept in the browser\'s storage for this page', ['.npz', '.meta.json', '.sha256'].every(x => kept.includes(label + x)) && kept.includes('SESSIONS.jsonl'), kept.join(','));
  const list = (await call('/api/captures')).body;
  check('the recordings list holds it, verified', list.length === 1 && list[0].label === label && list[0].integrity === 'ok', JSON.stringify(list).slice(0, 200));
  const placedMeta = JSON.parse(placedRun.text);
  check('the recording carries the layout and where the device sat, and its montage is built from them',
    placedMeta.montage_source === 'placement' && placedMeta.montage_error === null && placedMeta.montage_matches_device === true
    && placedMeta.electrode_layout.key === 'one-locus-4' && placedMeta.placement.slots.every(s => s.scalp.ten_ten === 'CPz')
    && placedMeta.montage.channels.length === 4, placedRun.text && placedRun.text.slice(0, 200));
  const other = await record(CHOICES.other), named = await record(CHOICES.named);
  const otherMeta = JSON.parse(other.text), namedMeta = JSON.parse(named.text);
  check('other records no position, and the place in the person\'s words',
    otherMeta.placement.slots.every(s => s.scalp.key === 'other' && s.over.length === 0) && otherMeta.placement.note === CHOICES.other.note, other.text && other.text.slice(0, 200));
  check('regions a person names are recorded as theirs, never as measured',
    namedMeta.placement.slots.every(s => s.over.map(r => r.region).join() === 'superior-parietal-lobule,precuneus-cortex' && s.over.every(r => r.derived === false)));
  if (process.env.PLACEMENT_OUT) writeFileSync(process.env.PLACEMENT_OUT, JSON.stringify({
    info: ONE, choices: CHOICES, manifests: { cpz: placedRun.text, other: other.text, named: named.text } }));

  /* Exports through the package's writers, as downloads. */
  const ex = await call('/api/export', { labels: [label], format: 'csv' });
  const s0 = ex.body.exported && ex.body.exported[0];
  check('an export reports what it cost and hands over the file', ex.ok && s0.samples > 0 && s0._name === label + '.csv' && blobs.has(s0._url), JSON.stringify(ex.body).slice(0, 200));
  check('the file is the csv the writer made', new TextDecoder().decode(blobs.get(s0._url)).split('\n')[0].includes('ch1'));
  const exBad = await call('/api/export', { labels: [label], format: 'xls' });
  check('an unknown format is refused in the program\'s words', !exBad.ok && exBad.body === 'unknown format "xls". The formats are npz, edf, bdf, csv, tsv or mat', exBad.body);

  /* An analysis of it. */
  const an = await call('/api/analyze', { analysis: 'summary', labels: [label], params: {} });
  check('the summary analysis runs on it', an.ok && an.body._analysis === 'summary' && an.body.channels.length === 4, JSON.stringify(an.body).slice(0, 160));
  const again = await call('/api/analyze', { analysis: 'summary', labels: [label], params: {} });
  check('the same question again is answered from what was computed', again.body._cached === true);
  /* A setting not a number, or out of the range in which the package's
     analysis computes a result, is refused before it runs in the words
     tests/analysis_settings.json gives, as the program refuses it. */
  {
    const cases = JSON.parse(readFileSync(join(HERE, 'analysis_settings.json'), 'utf8'));
    const wrong = [];
    for (const c of cases) {
      const r = await call('/api/analyze', { analysis: c.analysis, labels: [label], params: c.params });
      if (r.ok || r.status !== 400 || r.body !== c.words) wrong.push(`${JSON.stringify(c.params)} -> ${r.status} ${JSON.stringify(r.body).slice(0, 160)}`);
    }
    check('an analysis setting not a number or out of its range is refused in words naming it, as the program refuses it',
      cases.length >= 15 && wrong.length === 0, wrong.join(' || '));
  }
  /* A person's own analysis whose entry offers choices that are text runs
     with each, and a value its entry does not offer is refused before it
     runs, in the words tests/analysis_choices.json gives, as the program
     refuses it. True is taken where a choice is 1, as the library and the
     package take it. */
  {
    const held = JSON.parse(readFileSync(join(HERE, 'analysis_choices.json'), 'utf8'));
    pkg.analysis.ANALYSES.set('t_sided', { fn: (recordings, l, kw) => ({ side: kw.side ?? 'left', order: kw.order ?? 1, depth: kw.depth ?? '1' }),
      needsEvents: false, doc: 'Hands back what it was given.', params: held.params });
    const wrong = [];
    for (const c of held.runs) {
      const r = await call('/api/analyze', { analysis: 't_sided', labels: [label], params: c.params });
      if (!r.ok || Object.keys(c.gives).some(k => r.body[k] !== c.gives[k]) || JSON.stringify(r.body._params) !== JSON.stringify(c.params))
        wrong.push(`${JSON.stringify(c.params)} -> ${r.status} ${JSON.stringify(r.body).slice(0, 160)}`);
    }
    for (const c of held.refused) {
      const r = await call('/api/analyze', { analysis: 't_sided', labels: [label], params: c.params });
      if (r.ok || r.status !== 400 || r.body !== c.words) wrong.push(`${JSON.stringify(c.params)} -> ${r.status} ${JSON.stringify(r.body).slice(0, 160)}`);
    }
    // What the page's form sends for what it shows, a choice as its entry
    // holds it, runs here and comes back as it was sent.
    for (const c of held.form) {
      const r = await call('/api/analyze', { analysis: 't_sided', labels: [label], params: c.sends });
      if (!r.ok || Object.keys(c.sends).some(k => r.body[k] !== c.sends[k])) wrong.push(`${JSON.stringify(c.sends)} -> ${r.status} ${JSON.stringify(r.body).slice(0, 160)}`);
    }
    pkg.analysis.ANALYSES.delete('t_sided');
    const asTrue = await call('/api/analyze', { analysis: 'psd', labels: [label], params: { filtered: true } });
    const asOne = await call('/api/analyze', { analysis: 'psd', labels: [label], params: { filtered: 1 } });
    check('true is taken where a choice is 1, as the package takes it: its own psd runs with filtered given as true',
      asTrue.ok && asOne.ok && asTrue.body._params.filtered === true && JSON.stringify(asTrue.body.curves) === JSON.stringify(asOne.body.curves),
      JSON.stringify(asTrue.body).slice(0, 200));
    check('a person\'s own analysis takes a choice that is text, and a value its entry does not offer is refused in words listing the choices, as the program refuses it',
      held.runs.length >= 4 && held.refused.length >= 8 && held.form.length >= 3 && wrong.length === 0, wrong.join(' || '));
  }
  /* Two copies of this recording made as if detection ran throughout: one
     whose every sample is marked not judged, as on firmware older than 1.4.6,
     and one whose every sample is judged. The first gives no lead-off figure
     and every channel "not checked", which the panel says as contact not
     checked; the second gives a figure and each channel the device's
     judgment of its bits, which are all clear here: contact. */
  {
    const dir = await root.getDirectoryHandle('captures');
    const bytesOf = async name => new Uint8Array(await (await (await dir.getFileHandle(name)).getFile()).arrayBuffer());
    const members = zip.read(await bytesOf(label + '.npz'));
    const active = npy.read(members.find(([name]) => name === 'leadoff_active.npy')[1]);
    const flags = v => ({ ...active, data: { ...active.data, values: new Uint8Array(npy.len(active.data)).fill(v) } });
    const meta = JSON.parse(new TextDecoder().decode(await bytesOf(label + '.meta.json')));
    const copies = { unjudged: label + '_unjudged', judged: label + '_judged' };
    for (const [kind, copy] of Object.entries(copies)) {
      const arrays = [...members.filter(([n]) => n !== 'leadoff_judged.npy' && n !== 'leadoff_active.npy'),
                      ['leadoff_active.npy', npy.write(flags(1))], ['leadoff_judged.npy', npy.write(flags(kind === 'judged' ? 1 : 0))]];
      for (const [name, data] of [[copy + '.npz', zip.write(arrays, 0)],
                                  [copy + '.meta.json', new TextEncoder().encode(JSON.stringify({ ...meta, label: copy }))]]) {
        const w = await (await dir.getFileHandle(name, { create: true })).createWritable();
        await w.write(data);
        await w.close();
      }
    }
    const unchecked = await call('/api/analyze', { analysis: 'contact', labels: [copies.unjudged], params: {} });
    const checked = await call('/api/analyze', { analysis: 'contact', labels: [copies.judged], params: {} });
    check('the contact analysis of a recording whose contact was never judged gives no lead-off figure and every channel not checked, and one judged gives a figure and each channel the device\'s judgment',
      unchecked.ok && unchecked.body.leadoff_nonzero_frac === null && unchecked.body.leadoff_bytes.length === 0
      && unchecked.body.channels.every(c => c.contact === 'not checked')
      && checked.ok && checked.body.leadoff_nonzero_frac === 0 && checked.body.channels.every(c => c.contact === 'contact'),
      JSON.stringify([unchecked.body, checked.body]).slice(0, 300));
    await call('/api/delete', { labels: Object.values(copies) });
  }

  /* Training a head: refused until the device describes every window, then
     a run, its score, the person's slot, and training from what it kept. */
  const HT = { name: 'head_training', params: { pair: 'eyes', rep_length: 26, reps: 4, note: '' }, tier: 'basic', placement: CHOICES.cpz };
  const h0 = messages.length;
  await call('/api/run', HT);
  await until('the refusal is said', () => after(h0, 'error').length > 0 || after(h0, 'done').length > 0, 10000);
  check('head training refuses while the device describes one window every 30 seconds, in the library\'s words',
    after(h0, 'error').map(m => m.text).join() === "the device describes one window every 30 seconds, and a head is "
      + "trained on every window: set the model's interval to 0 first" && !after(h0, 'saved').length, JSON.stringify(after(h0, 'error')));
  await until('the live view is back after the refusal', () => status().live && !status().running);
  const every = await call('/api/config', { model_cadence: 0 });
  check('one press sets the device to describe every window', every.ok && dev.s.interval === 0 && every.body.status.actual.model_interval === 0,
    JSON.stringify(every.body).slice(0, 160));
  const h1 = messages.length;
  const started = await call('/api/run', HT);
  await until('head training finishes', () => after(h1, 'done').length > 0 || after(h1, 'error').length > 0, 40000);
  const hs = after(h1, 'saved')[0];
  check('head training trains a head and scores it on windows it never trained on', started.ok && hs && !after(h1, 'error').length
    && hs.no_head === null && hs.score && hs.score.total > 0 && hs.score.correct === hs.score.total && hs.score.chance === 0.5 && typeof hs.head === 'string',
    JSON.stringify(hs ? { score: hs.score, no_head: hs.no_head } : after(h1, 'error')));
  check('the saved message is the program\'s, with the head and its score and no files',
    hs && !('recording' in hs) && !('training' in hs) && ['head', 'score', 'no_head', 'meta'].every(k => k in hs));
  const head = hs && P.decodeHead(P.fromHex(hs.head));
  check('the head takes the device\'s embedding and is named for the second state',
    head && head.inDim === 96 && head.outDim === 1 && head.name === 'Eyes closed' && head.encoderId === ENCODER, head && JSON.stringify({ i: head.inDim, n: head.name }));
  const tr = await call('/api/training/' + hs.label);
  const training = tr.ok ? JSON.parse(tr.body) : null;
  check('its training data is kept beside the recording, every window it kept, labeled',
    training && training.windows.length === 104 && training.encoderId === ENCODER && training.name === 'Eyes closed'
    && JSON.stringify(training.score) === JSON.stringify(hs.score) && training.windows.every(w => w.embedding.length === 96 && (w.label === 0 || w.label === 1)),
    tr.ok ? tr.body.slice(0, 160) : tr.body);
  check('a recording without training data says so', (await call('/api/training/' + label)).status === 404
    && (await call('/api/training/..%2Fx')).status === 400);
  check('the recordings list holds it, verified, beside its training data',
    (await call('/api/captures')).body.some(c => c.label === hs.label && c.integrity === 'ok'));
  await until('the live view is back after the run', () => dev.s.streaming && status().live && !status().running);

  /* Head training on states of the person's own: two or more, written one
     to a line, taught in turn, the head named for the second, the recording
     saying each state and its cue words, and states not so written refused
     in the library's words before anything is recorded. */
  const htp = exps.find(e => e.name === 'head_training');
  check('head training offers its pairs and the person\'s own, written in states',
    htp && htp.params.find(p => p.name === 'pair').choices.join() === 'eyes,jaw,mental,own'
    && htp.params.find(p => p.name === 'states').type === 'textarea', JSON.stringify(htp && htp.params));
  const OWN_STATES = { ...HT, params: { ...HT.params, pair: 'own', states: 'Calm | Relax.\nCount | Count backwards from one hundred.' } };
  const o0 = messages.length;
  const ownRun = await call('/api/run', OWN_STATES);
  await until('head training on the person\'s own states finishes', () => after(o0, 'done').length > 0 || after(o0, 'error').length > 0, 40000);
  const os = after(o0, 'saved')[0], ownMeta = os ? await manifest(os.label) : {};
  check('it trains a head named for the second state, and the recording says each state and the words that cued it',
    ownRun.ok && os && !after(o0, 'error').length && typeof os.head === 'string' && P.decodeHead(P.fromHex(os.head)).name === 'Count'
    && ownMeta.pair === 'own' && JSON.stringify(ownMeta.states) === JSON.stringify([['Calm', 'Relax.'], ['Count', 'Count backwards from one hundred.']]),
    JSON.stringify(os ? { head: os.head && os.head.slice(0, 16), no_head: os.no_head, pair: ownMeta.pair, states: ownMeta.states } : after(o0, 'error')));
  const ownTraining = os ? JSON.parse((await call('/api/training/' + os.label)).body) : null;
  check('its training data names the states its head tells apart',
    ownTraining && JSON.stringify(ownTraining.states) === JSON.stringify(['Calm', 'Count']) && ownTraining.name === 'Count' && ownTraining.windows.length === 104,
    ownTraining && JSON.stringify({ states: ownTraining.states, name: ownTraining.name, windows: ownTraining.windows.length }));
  const n0 = messages.length;
  await call('/api/run', { ...OWN_STATES, params: { ...OWN_STATES.params, states: 'nonsense' } });
  await until('the refusal of states not so written is said', () => after(n0, 'error').length > 0 || after(n0, 'done').length > 0, 10000);
  check('states not written one to a line as name | cue words are refused in the library\'s words, and nothing is recorded',
    after(n0, 'error').map(m => m.text).join() === 'line 1 of states needs "name | cue words": "nonsense"' && !after(n0, 'saved').length,
    JSON.stringify(after(n0, 'error')));
  await until('the live view is back after the refusal', () => dev.s.streaming && status().live && !status().running);

  /* Into the person's slot, with the stream paused for it. */
  const u0 = dev.ops.writes.length;
  const put = await call('/api/heads/upload', { head: hs.head, slot: 2, select: true });
  const two = put.ok && put.body.heads.find(x => x.slot === 2);
  check('the head goes into the slot the person chose, and is selected', two && two.state === 'valid' && two.name === 'Eyes closed'
    && put.body.active_head === 2 && P.toHex(dev.s.heads.get(2).bytes) === hs.head, JSON.stringify(put.body).slice(0, 200));
  const uw = dev.ops.writes.slice(u0);
  check('the stream stops for it and starts again', uw[0] === 'stop_stream' && uw.indexOf('select_head') > 0
    && uw.lastIndexOf('start_stream') > uw.indexOf('select_head') && dev.s.streaming, uw.join(','));
  const own = await call('/api/heads/upload', { head: hs.head, slot: 0 });
  check('the device\'s own slot is never written', !own.ok && own.status === 409
    && own.body === "slot 0 is not one of yours: yours are 1 to 4, and slot 0 holds the device's own head", own.body);
  const past = await call('/api/heads/upload', { head: hs.head, slot: 5 });
  const notHex = await call('/api/heads/upload', { head: 'not hex', slot: 1 });
  check('a slot the device lacks, and a head that is not hex, are refused', past.status === 409 && notHex.status === 400
    && notHex.body === "the head is a head file's bytes, as hex", `${past.body} | ${notHex.body}`);
  /* A device checks a head against the encoder it has loaded. Here that
     encoder is made narrower than the device's info gave, so a head the
     package passes goes over whole and the device refuses it for its shape. */
  dev.s.width = 64;
  const updates0 = dev.ops.updates.length;
  const refusedHead = await call('/api/heads/upload', { head: hs.head, slot: 4 });
  dev.s.width = 96;
  check('a head the device refuses is said in a plain sentence of the head, and its slot stays empty', refusedHead.status === 409
    && refusedHead.body === "the device refused the head because the head's dimensions do not fit this device"
    && !dev.s.heads.has(4) && dev.ops.updates.slice(updates0).includes('finish'), refusedHead.body);
  await until('the live view is back after the refused head', () => dev.s.streaming && status().live);

  /* Training of the person's own: from the file, and a head from elsewhere. */
  const again2 = await call('/api/heads/train', { training });
  check('the file trains the head the run trained, with the same score', again2.ok && again2.body.head === hs.head
    && JSON.stringify(again2.body.score) === JSON.stringify(hs.score) && again2.body.no_head === null && again2.body.windows === 104,
    JSON.stringify(again2.body).slice(0, 200));
  const oneState = await call('/api/heads/train', { training: { ...training, windows: training.windows.filter(w => w.label === 1) } });
  check('a file of one state trains no head, and says why', oneState.ok && oneState.body.head === null
    && oneState.body.no_head === 'every window in the file is labeled 1, and a head that tells two states apart needs both', JSON.stringify(oneState.body));
  const two2 = y => training.windows.filter(w => w.label === y).slice(0, 2);
  const few = await call('/api/heads/train', { training: { ...training, windows: [...two2(0), ...two2(1)] } });
  check('a file of no more windows than an embedding has values trains no head, and says so in a plain sentence, as the program says it', few.ok && few.body.head === null
    && few.body.no_head === 'the file holds 4 windows, and a head for an embedding of 96 values needs more than 96', JSON.stringify(few.body));
  const notTraining = await call('/api/heads/train', { training: { nothing: 1 } });
  check('what is not training data is refused in the program\'s words', !notTraining.ok && notTraining.status === 400
    && notTraining.body === 'this is not training data: it has no list of windows', notTraining.body);
  const elsewhere = P.buildHead([Array.from({ length: 96 }, (_, i) => (i % 5) - 2)], [0], [0.01], { name: 'mine', encoderId: ENCODER });
  const theirs = await call('/api/heads/upload', { head: P.toHex(elsewhere), slot: 3 });
  const three = theirs.ok && theirs.body.heads.find(x => x.slot === 3);
  check('a head trained elsewhere goes in as it is, and the selection stays', three && three.name === 'mine' && theirs.body.active_head === 2
    && P.toHex(dev.s.heads.get(3).bytes) === P.toHex(elsewhere), JSON.stringify(theirs.body).slice(0, 200));

  /* Out of the person's slot. */
  const out2 = await call('/api/heads/remove', { slot: 2 });
  check('a head comes out of the person\'s slot, and what was selected with it', out2.ok
    && out2.body.heads.find(x => x.slot === 2).state === 'empty' && out2.body.active_head === null && !dev.s.heads.has(2) && dev.s.streaming,
    JSON.stringify(out2.body).slice(0, 200));
  const keepOwn = await call('/api/heads/remove', { slot: 0 });
  check('the device\'s own head is never removed', !keepOwn.ok && keepOwn.status === 409 && keepOwn.body.startsWith('slot 0 is not one of yours') && dev.s.heads.has(0), keepOwn.body);
  await call('/api/heads/remove', { slot: 3 });

  /* A dropped link is made again by itself, as the same connection, and the
     device is used again as it was. */
  const d0 = messages.length, conn0 = link.state().devs.get('stand-in-1').link, connects0 = dev.s.connects;
  dev.drop();
  await until('the drop is said', () => after(d0, 'error').some(m => m.text.startsWith('The device dropped out. Reconnecting')));
  check('while it reconnects the page says it is connecting', status().connecting && !status().connected);
  await until('it reconnects', () => after(d0, 'note').some(m => m.text === 'reconnected') && status().live, 10000);
  check('the link is connected again as the same connection, held in the chain once, its session kept',
    link.state().devs.get('stand-in-1').link === conn0 && conn0.connected && dev.s.connects === connects0 + 1
    && link.state().chain.devices.filter(l => l === conn0).length === 1 && conn0.session.clock !== null,
    `connects ${dev.s.connects}, chain ${link.state().chain.devices.length}`);
  const afterDrop = await record(CHOICES.cpz);
  check('a run on the device after the drop records', afterDrop.r.ok && afterDrop.done && afterDrop.done.labels.length === 1
    && !after(afterDrop.from, 'error').length && JSON.parse(afterDrop.text).n > 0 && !('aborted' in JSON.parse(afterDrop.text)),
    JSON.stringify(after(afterDrop.from, 'error')));

  /* Another tab takes the device, and Use it here takes it back. */
  const t0 = messages.length;
  // The other tab, which loses the device again when this one takes it back.
  locks.request('intomind-command-center:stand-in-1', { steal: true }, () => new Promise(() => {})).catch(() => {});
  await until('the move is said', () => after(t0, 'error').some(m => m.text.startsWith('The device moved to another tab')));
  check('the page offers to use it here', status().link_action === 'Use it here' && !status().connected);
  await link.choose('stand-in-1');
  await until('it is back here', () => status().connected && status().live);
  check('taking it back does not ask the chooser again', asked === 1);

  /* A second device, connected beside the first. */
  const U1 = 'stand-in-1', U2 = 'stand-in-2';
  const dev2 = standIn({ id: U2, hw: 'b0b1b2b3b4b5b6b7', name: "Bea's Green IntoMind One" });
  offered = dev2.device;
  await link.choose();
  await until('the second device streams', () => linkedOf(U2) && linkedOf(U2).live);
  const both = status().linked;
  check('one status lists both devices, each connected, in the order they came, and the top still describes the first',
    both.length === 2 && both[0].device === U1 && both[1].device === U2 && both.every(x => x.connected && x.state === 'streaming')
    && status().caps.device_id === 'a0a1a2a3a4a5a6a7' && !('unit' in status()), JSON.stringify(both).slice(0, 200));
  check('each device has its own entry, from its own profile and its own identity',
    linkedOf(U1).caps.device_id === 'a0a1a2a3a4a5a6a7' && linkedOf(U2).caps.device_id === 'b0b1b2b3b4b5b6b7' && linkedOf(U2).caps.wiring.layout.key === 'one-locus-4');
  const m2 = messages.length;
  await until('both devices stream to the page, each data message naming its device',
    () => after(m2, 'data').some(m => m.device === U1) && after(m2, 'data').some(m => m.device === U2));
  const which = await call('/api/model');
  // The first device was renamed Bea's Green above, and the second reports Ada's Blue of itself.
  check('a route about one device, with two connected and none named, says which are connected, as the program does',
    !which.ok && which.status === 400 && which.body === `2 devices are connected, so name one in device: ${U1} (Bea's Green IntoMind One), ${U2} (Ada's Blue IntoMind One)`, which.body);
  const nobody = await call('/api/model?device=stand-in-9');
  check('a device named that is not here is refused, naming those that are', !nobody.ok && nobody.status === 409
    && nobody.body.startsWith('stand-in-9 is not connected. Connected: stand-in-1'), nobody.body);
  const g2 = await call('/api/config', { gain: 6, device: U2 });
  check('a setting changes the device named in the body and no other, and answers the whole status',
    g2.ok && g2.body.applied.gain === 6 && g2.body.status.linked.find(x => x.device === U2).actual.gain === 6
    && dev2.s.gainCode === P.GAIN_BY_CODE.indexOf(6) && dev.s.gainCode === P.GAIN_BY_CODE.indexOf(12), JSON.stringify(g2.body).slice(0, 120));
  await until('the first device is still at its own gain', () => linkedOf(U1).actual.gain === 12);
  const gq = await call(`/api/model?device=${U2}`);
  check('a GET names its device in the query', gq.ok && gq.body.supported === true, JSON.stringify(gq.body).slice(0, 80));
  const unnamedBattery = await call('/api/battery'), batteryU2 = await call(`/api/battery?device=${U2}`);
  check('with two connected, the device panel\'s reads name their device as every route does', unnamedBattery.status === 400
    && unnamedBattery.body.startsWith('2 devices are connected, so name one in device: ') && batteryU2.ok && batteryU2.body.millivolts === 3920,
    `${unnamedBattery.body} | ${JSON.stringify(batteryU2.body)}`);
  const bondsU2 = await call('/api/clear_bonds', { device: U2 });
  check('Forget other computers reaches the device named and no other', bondsU2.ok && dev2.s.bonds === 1 && dev.s.bonds === 1);
  const inputU2 = await call('/api/prediction_input', { device: U2, source: 'natural' });
  check('what the model reads is set on the device named and no other', inputU2.ok && dev2.s.input.source === 1 && dev.s.input.source === 0);
  await call('/api/prediction_input', { device: U2, source: 'stream' });
  dev2.s.loff = 0b0001;
  const c2 = await call('/api/contact_check', { device: U2 });
  check('contact is checked on the device named', c2.ok && c2.body.channels.join() === 'false,true,true,true' && dev.s.leadoff === false, JSON.stringify(c2.body));
  dev2.s.loff = 0;
  await until('the second device is live again after its check', () => linkedOf(U2).live);

  /* One recording run on both, each saved as its own with the same events,
     each device's own setup landing in its own recording: where it sits,
     and who wears it. */
  const together = { ...BASELINE, params: { ...BASELINE.params, seconds: 1.5 }, devices: [U1, U2],
    setup: { [U1]: { placement: CHOICES.cpz, subject_id: 'ada' }, [U2]: { placement: { position: 'O1', note: '', over: {} }, subject_id: 'bea' } } };
  const j0 = messages.length;
  const jr = await call('/api/run', together);
  check('a run starts on both devices and answers its id, its devices and each device\'s settings',
    jr.ok && jr.body.ok && /^[0-9a-f]{8}$/.test(jr.body.run) && JSON.stringify(jr.body.devices) === JSON.stringify([U1, U2])
    && jr.body.cfgs[U1].subject_id === 'ada' && jr.body.cfgs[U2].subject_id === 'bea' && jr.body.cfg.gain === 12 && jr.body.cfgs[U2].gain === 6,
    JSON.stringify(jr.body).slice(0, 200));
  const J = jr.body.run;
  await until('it is recording on both', () => linkedOf(U1).run === J && linkedOf(U2).run === J);
  check('while it records, the status lists the run with its devices, and each device says which run has it',
    JSON.stringify(status().runs) === JSON.stringify([{ run: J, name: 'baseline', devices: [U1, U2], params: together.params }])
    && status().linked.every(x => x.running === 'baseline'), JSON.stringify(status().runs));
  const st = after(j0, 'started')[0];
  check('the started message carries the run, its devices, and every device\'s settings',
    st && st.run === J && JSON.stringify(st.devices) === JSON.stringify([U1, U2]) && st.cfgs[U2].gain === 6 && !('units' in st), JSON.stringify(st).slice(0, 160));
  const shadowed = [U1, U2].flatMap(u => { const l = link.state().devs.get(u).link; return [...ownMethods(l), ...ownMethods(l.session)].map(k => `${u}: ${k}`); });
  check('while they record, no device\'s connection or session carries a method of its own in place of the package\'s', shadowed.length === 0, shadowed.join(', '));
  const mk = await call('/api/marker', { name: 'together' });
  check('a marker with one run going needs no run named, and the message names the run and its devices',
    mk.ok && mk.body.cond === 'together' && after(j0, 'marker').some(m => m.run === J && JSON.stringify(m.devices) === JSON.stringify([U1, U2])));
  await until('the run on both finishes', () => after(j0, 'done').length > 0 || after(j0, 'error').length > 0, 15000);
  const jd = after(j0, 'done')[0];
  check('the run is done with a recording from each device, and says which run it was',
    jd && jd.labels.length === 2 && jd.run === J && !after(j0, 'error').length, JSON.stringify(after(j0, 'error')));
  check('every message of the run carries its run and the devices it concerns, each saved naming its own device',
    messages.slice(j0).filter(m => m.run === J).every(m => Array.isArray(m.devices))
    && JSON.stringify(after(j0, 'saved').map(m => m.devices)) === JSON.stringify([[U1], [U2]]),
    JSON.stringify(after(j0, 'saved').map(m => [m.label, m.devices])));
  const [L1, L2] = jd.labels;
  check('each recording is named by its device, with its own gain',
    /_g12_\d{8}-\d{6}_a0a1a2a3a4a5a6a7$/.test(L1) && /_g6_\d{8}-\d{6}_b0b1b2b3b4b5b6b7$/.test(L2), `${L1} ${L2}`);
  const [M1, M2, E1, E2] = [await manifest(L1), await manifest(L2), await read(L1 + '.events.json'), await read(L2 + '.events.json')];
  check('both recordings carry the same events, the marker among them', E1 !== null && E1 === E2 && E1.includes('together'), `${E1 && E1.slice(0, 80)} | ${E2 && E2.slice(0, 80)}`);
  check('each recording carries its own device, settings and position, and the run\'s own fields',
    M1.device_id === 'a0a1a2a3a4a5a6a7' && M2.device_id === 'b0b1b2b3b4b5b6b7' && M1.gain === 12 && M2.gain === 6
    && M1.placement.slots[0].scalp.ten_ten === 'CPz' && M2.placement.slots[0].scalp.ten_ten === 'O1'
    && M1.experiment === 'baseline' && M2.experiment === 'baseline' && M1.started_utc === M2.started_utc && M2.n > 0,
    `${M1.device_id} ${M2.device_id} ${M1.gain} ${M2.gain} ${M2.experiment} n=${M2.n}`);
  check('each recording says who wore its device, from that device\'s own setup, through the package as it is',
    M1.subject_id === 'ada' && M2.subject_id === 'bea', `${M1.subject_id} | ${M2.subject_id}`);
  check('the signal each recording describes is its own device\'s', M1.signal !== M2.signal && M2.signal === linkedOf(U2).actual.processing.description,
    `${M1.signal} | ${M2.signal}`);
  check('each recording names the other made in the same run', JSON.stringify(M1.together) === JSON.stringify([L2])
    && JSON.stringify(M2.together) === JSON.stringify([L1]), `${JSON.stringify(M1.together)} | ${JSON.stringify(M2.together)}`);
  const grouped = (await call('/api/captures')).body.filter(c => [L1, L2].includes(c.label));
  check('the recordings list carries together for each, so the page can group them by their run',
    grouped.length === 2 && grouped.every(c => Array.isArray(c.together) && c.together.length === 1), JSON.stringify(grouped.map(c => c.together)));
  check('each recording says which run made it, the experiment and when it started to the millisecond, the same in both, as the list carries it',
    M1.run && JSON.stringify(M1.run) === JSON.stringify(M2.run) && M1.run.experiment === 'baseline'
    && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/.test(M1.run.started_utc)
    && grouped.every(c => JSON.stringify(c.run) === JSON.stringify(M1.run)) && JSON.stringify(placedMeta.run) !== JSON.stringify(M1.run),
    JSON.stringify([M1.run, M2.run, placedMeta.run]));
  const badSetup = await call('/api/run', { ...together, setup: { [U1]: { wearer: 'ada' } } });
  const twice = await call('/api/run', { ...together, devices: [U1, U1] });
  check('a setup that is not so written, and a device named twice, are refused in the program\'s words',
    badSetup.status === 400 && badSetup.body === "a device's setup takes subject_id and placement, not wearer"
    && twice.status === 400 && twice.body === `devices names ${U1} twice`, `${badSetup.body} | ${twice.body}`);

  /* Stop ends a run of several at once, each device saved. */
  const st0 = messages.length;
  await call('/api/run', { ...together, params: { ...together.params, seconds: 30 } });
  await until('the long run records on both', () => linkedOf(U1).running === 'baseline' && linkedOf(U2).running === 'baseline');
  await call('/api/marker', { name: 'before stop' });
  const pressed = Date.now();
  const stopped = await call('/api/stop', {});
  await until('Stop ends the run of several', () => after(st0, 'done').length > 0 || after(st0, 'error').length > 0, 10000);
  const sd = after(st0, 'done')[0], stoppedIn = Date.now() - pressed;
  const [S1, S2] = sd ? sd.labels : [];
  const [SM1, SM2] = sd ? [await manifest(S1), await manifest(S2)] : [{}, {}];
  check('Stop ends a run of several at once, answering the run it stopped, and each device is saved, with the same events',
    sd && sd.labels.length === 2 && stoppedIn < 5000 && stopped.ok && stopped.body.ok === true && stopped.body.run === sd.run
    && !after(st0, 'error').length && SM1.n > 0 && SM2.n > 0 && !('aborted' in SM1) && !('aborted' in SM2)
    && (await read(S1 + '.events.json')) === (await read(S2 + '.events.json')) && (await read(S1 + '.events.json')).includes('before stop'),
    `${stoppedIn} ms, ${JSON.stringify(sd)}`);
  await until('both are live again after the stop', () => linkedOf(U1).live && linkedOf(U2).live && !linkedOf(U1).running);
  check('with nothing going, Stop says so, and so does a run named that is not going',
    JSON.stringify((await call('/api/stop', {})).body) === JSON.stringify({ ok: false, reason: 'nothing running' })
    && JSON.stringify((await call('/api/stop', { run: J })).body) === JSON.stringify({ ok: false, reason: `no run ${J} is going` }));

  /* Two runs at once on different devices, each with its own id, Stop and
     markers. A device one run has is refused to another in the library's
     words, with the run that has it. */
  const RECORD = { name: 'record', params: { markers: 'one,two', max_seconds: 600, note: '', tone_start: 'none', tone_change: 'none', tone_end: 'none' }, tier: 'basic' };
  const tw0 = messages.length;
  const ra = await call('/api/run', { ...RECORD, devices: [U1], setup: { [U1]: { placement: CHOICES.cpz, subject_id: 'ada' } } });
  const rb = await call('/api/run', { ...RECORD, devices: [U2], setup: { [U2]: { placement: { position: 'O1', note: '', over: {} }, subject_id: 'bea' } } });
  const [RA, RB] = [ra.body.run, rb.body.run];
  check('two runs start at once on different devices, each with its own id', ra.ok && rb.ok && RA !== RB
    && JSON.stringify(ra.body.devices) === JSON.stringify([U1]) && JSON.stringify(rb.body.devices) === JSON.stringify([U2]), `${JSON.stringify(ra.body).slice(0, 100)} | ${JSON.stringify(rb.body).slice(0, 100)}`);
  await until('both runs record', () => after(tw0, 'elapsed').some(m => m.run === RA) && after(tw0, 'elapsed').some(m => m.run === RB));
  check('the status lists both runs, and each device the run that has it',
    status().runs.map(r => r.run).join() === `${RA},${RB}` && linkedOf(U1).run === RA && linkedOf(U2).run === RB, JSON.stringify(status().runs));
  const busy = await call('/api/run', { ...BASELINE, devices: [U1], setup: { [U1]: { placement: CHOICES.cpz } } });
  check('a device one run is recording is refused to another, in the library\'s words, with the run that has it',
    busy.status === 409 && busy.body === `record is running: Bea's Green IntoMind One (a0a1a2a3a4a5a6a7) is already being recorded, `
      + 'and a second recording of a device that can restart its sample count restarts that count in the middle of the first', busy.body);
  const unsaidStop = await call('/api/stop', {}), unsaidMark = await call('/api/marker', { name: 'x' });
  check('with two runs going, Stop and a marker that name none are refused, listing both',
    unsaidStop.status === 400 && unsaidMark.status === 400 && [unsaidStop.body, unsaidMark.body].every(b => b.includes(RA) && b.includes(RB) && b.startsWith('2 runs are going, so name one in run: ')),
    `${unsaidStop.body} | ${unsaidMark.body}`);
  await call('/api/marker', { run: RA, name: 'first marker' });
  await call('/api/marker', { run: RB, name: 'second marker' });
  check('each marker message names its run and its device', after(tw0, 'marker').map(m => `${m.run}:${m.devices.join()}:${m.event.cond}`).join('|') === `${RA}:${U1}:first marker|${RB}:${U2}:second marker`,
    JSON.stringify(after(tw0, 'marker')));
  check('each run\'s markers reach the page under its run', after(tw0, 'markers').filter(m => m.run === RA).length === 1
    && after(tw0, 'markers').filter(m => m.run === RB).length === 1 && after(tw0, 'markers').every(m => m.names.join() === 'one,two'));
  const sa = await call('/api/stop', { run: RA });
  // A run's end is said, and the status that lists the runs follows once
  // its device is put back as it was.
  await until('the first run ends', () => after(tw0, 'done').some(m => m.run === RA) && status().runs.every(r => r.run !== RA), 10000);
  check('Stop of the first run ends it and leaves the second recording', sa.ok && sa.body.ok && sa.body.run === RA
    && status().runs.map(r => r.run).join() === RB && linkedOf(U1).run === null && linkedOf(U2).run === RB, JSON.stringify(status().runs));
  await sleep(300);
  const sb = await call('/api/stop', {});
  await until('the second run ends', () => after(tw0, 'done').some(m => m.run === RB) && status().runs.length === 0, 10000);
  check('with one run left, Stop needs no run named', sb.ok && sb.body.ok && sb.body.run === RB && status().runs.length === 0);
  const [DA] = after(tw0, 'done').find(m => m.run === RA).labels, [DB] = after(tw0, 'done').find(m => m.run === RB).labels;
  const conds = async n => JSON.parse(await read(n + '.events.json')).filter(e => e.kind === 'marker').map(e => e.cond);
  check('each run\'s recording holds only its own markers, and its own wearer',
    (await conds(DA)).join() === 'first marker' && (await conds(DB)).join() === 'second marker'
    && (await manifest(DA)).subject_id === 'ada' && (await manifest(DB)).subject_id === 'bea',
    `${await conds(DA)} | ${await conds(DB)}`);
  check('every message of each run carries its own run and its own device',
    messages.slice(tw0).filter(m => m.run === RA).every(m => m.devices.join() === U1) && messages.slice(tw0).filter(m => m.run === RB).every(m => m.devices.join() === U2));
  await until('both are live again after the runs', () => linkedOf(U1).live && linkedOf(U2).live);

  /* An analysis of several recordings: one that takes one recording runs on
     each, every result answered, and the spectrum of several is its overlay. */
  const each = await call('/api/analyze', { analysis: 'summary', labels: [L1, L2], params: {} });
  check('a one-recording analysis of two runs on each, answering the first\'s result with every result beside it, each naming its recording',
    each.ok && each.body._analysis === 'summary' && each.body.channels.length === 4 && each.body.results.length === 2
    && each.body.results.map(r => r._label).join() === `${L1},${L2}` && each.body.results[1].channels.length === 4
    && JSON.stringify(each.body.results[0].channels) === JSON.stringify(each.body.channels), JSON.stringify(each.body).slice(0, 200));
  const overlay = await call('/api/analyze', { analysis: 'psd', labels: [L1, L2], params: {} });
  check('the spectrum of several is their overlay', overlay.ok && overlay.body.kind === 'compare'
    && overlay.body.series.map(s => s.label).join() === `${L1},${L2}` && !('results' in overlay.body), JSON.stringify(overlay.body).slice(0, 120));
  const partly = await call('/api/analyze', { analysis: 'summary', labels: [L1, 'no_such_recording'], params: {} });
  check('a recording whose analysis fails says why in its place, and the request fails only when every one does',
    partly.ok && partly.body.results[1]._label === 'no_such_recording' && typeof partly.body.results[1]._error === 'string' && !('_error' in partly.body.results[0])
    && (await call('/api/analyze', { analysis: 'summary', labels: ['no_such_a', 'no_such_b'], params: {} })).status === 400,
    JSON.stringify(partly.body).slice(0, 200));

  /* A file of the person's own: a module that registers with the package's
     registries, loaded through the link as the program loads a Python file
     named on its command line, what it registered offered and run like the
     package's own, and nothing loaded from anywhere but the file. */
  const MINE = [
    'import { experiments, analysis } from "@intomind/sdk";',
    'const baseline = experiments.REGISTRY.get("baseline").fn;',
    'experiments.experiment("t_mine", "A protocol of my own.", [{ name: "seconds", type: "number", default: 1 }],',
    '  (dev, emit, p, ctx) => baseline(dev, emit, { ...p, note: "", tone_start: "none", tone_end: "none" }, ctx));',
    'analysis.ANALYSES.set("t_counted", { fn: (recordings, labels) => ({ n: labels.length, cues: labels.map((l) => analysis.events(recordings, l).length) }),',
    '  needsEvents: false, doc: "How many recordings, and the cues in each.", params: [], several: true });',
    ''].join('\n');
  const fetched = [];
  globalThis.fetch = (...a) => { fetched.push(a); return Promise.reject(new Error('nothing is fetched')); };
  const l0 = messages.length;
  await link.load({ name: 'mine.js', text: async () => MINE });
  const st1 = status();
  check('the status says what the file registered, as the program says what it loaded',
    JSON.stringify(st1.loaded) === JSON.stringify([{ path: 'mine.js', experiments: ['t_mine'], analyses: ['t_counted'] }]) && st1.load_errors.length === 0,
    JSON.stringify([st1.loaded, st1.load_errors]));
  check('nothing is loaded from anywhere but the file: nothing was fetched, and the page allows a module of the file\'s own bytes, no script elsewhere, and no connection elsewhere but the update site and the address reports of an issue go to',
    fetched.length === 0 && PAGE.includes("script-src 'unsafe-inline' 'self' blob:;")
    && PAGE.includes("connect-src 'self' https://download.intomind.com https://feedback.intomind.com;")
    && PAGE.includes('<script type="importmap">{"imports":{"@intomind/sdk":"./vendor/intomind-sdk-1.4.5/index.js"}}</script>'));
  const exps2 = (await call('/api/experiments')).body, anas2 = (await call('/api/analyses')).body;
  check('what it registered is offered beside the package\'s own, the analysis marked as taking several',
    exps2.length === exps.length + 1 && exps2.at(-1).name === 't_mine' && exps2.at(-1).params[0].name === 'seconds'
    && anas2.length === 8 && anas2.at(-1).name === 't_counted' && anas2.at(-1).several === true && anas2.slice(0, 7).every(a => a.several === false),
    `${exps2.map(e => e.name)} | ${anas2.map(a => a.name + ':' + a.several)}`);
  const mine = await call('/api/run', { name: 't_mine', params: { seconds: 1.5 }, tier: 'basic', devices: [U1, U2], setup: together.setup });
  await until('the person\'s own experiment runs on both devices', () => mine.ok && (after(l0, 'done').some(m => m.run === mine.body.run) || after(l0, 'error').some(m => m.run === mine.body.run)), 15000);
  const md = mine.ok ? after(l0, 'done').find(m => m.run === mine.body.run) : null;
  const [MM1, MM2] = md ? [await manifest(md.labels[0]), await manifest(md.labels[1])] : [{}, {}];
  check('it runs across several devices through the package\'s own steps, each saved as its own recording under the run of its own name',
    mine.ok && md && md.labels.length === 2 && MM1.experiment === 'baseline' && MM2.experiment === 'baseline' && MM1.run.experiment === 't_mine'
    && JSON.stringify(MM1.run) === JSON.stringify(MM2.run) && MM1.subject_id === 'ada' && MM2.subject_id === 'bea' && MM2.n > 0
    && messages.slice(l0).filter(m => m.run === mine.body.run).every(m => Array.isArray(m.devices)),
    mine.ok ? JSON.stringify([md, MM1.run, MM2.subject_id]) : mine.body);
  /* Why head training trained no head reaches the page in the words a
     head trained from a file is refused in, as the program says it: here an
     experiment of the test's own says it as the package words a refusal of
     the head's fit. */
  pkg.experiments.experiment('t_no_head', 'Saves nothing, and says why no head was trained.', [], async (dev, emit) => {
    await emit({ type: 'saved', label: 'none', meta: { n: 0, fs_effective: 0, gaps_announced: 0 }, head: null, score: null,
      no_head: 'no head was trained: every row of embeddings holds 1 value, and a ridge is chosen from rows of at least two values; give a ridge to fit a head to rows of one value' });
    return [];
  });
  const l1 = messages.length;
  const noHead = await call('/api/run', { name: 't_no_head', params: {}, tier: 'basic', devices: [U1, U2], setup: together.setup });
  await until('the run saying why no head was trained ends', () => noHead.ok && after(l1, 'done').some(m => m.run === noHead.body.run), 15000);
  const noHeadSaid = after(l1, 'saved').filter(m => noHead.ok && m.run === noHead.body.run).map(m => m.no_head);
  check('why a run trained no head is said plainly, as a head trained from a file is refused',
    JSON.stringify(noHeadSaid) === JSON.stringify(['no head was trained: every embedding holds 1 value, and the Command Center trains a head only from embeddings of at least two values']),
    JSON.stringify(noHead.ok ? noHeadSaid : noHead.body));
  pkg.experiments.REGISTRY.delete('t_no_head');
  const counted = await call('/api/analyze', { analysis: 't_counted', labels: [L1, L2], params: {} });
  check('an analysis registered to take several runs once on all the selected recordings, reading their cues through the package',
    counted.ok && counted.body._analysis === 't_counted' && counted.body.n === 2 && JSON.stringify(counted.body.cues) === JSON.stringify([1, 1]) && !('results' in counted.body),
    JSON.stringify(counted.body));
  const BROKEN = [
    'import { experiments } from "@intomind/sdk";',
    'experiments.experiment("t_half", "Registered, and then the file fails.", [], async () => []);',
    'throw new Error("this file is broken");',
    ''].join('\n');
  await link.load({ name: 'broken.js', text: async () => BROKEN });
  await link.load({ name: 'notes.txt', text: async () => 'these are notes, not a module (' });
  const st2 = status();
  check('a file that fails is reported with its error and its line and leaves nothing registered, and so is one that is not JavaScript',
    st2.load_errors.length === 2 && JSON.stringify(st2.load_errors[0]) === JSON.stringify({ path: 'broken.js', error: 'this file is broken (line 3)' })
    && st2.load_errors[1].path === 'notes.txt' && /^Unexpected identifier/.test(st2.load_errors[1].error)
    && st2.loaded.length === 1 && !(await call('/api/experiments')).body.some(e => e.name === 't_half'),
    JSON.stringify(st2.load_errors));
  /* The developer guide's cued experiment of one's own, as the guide writes
     it, loaded as a person's file and run on one device, as the program's
     tests run the guide's Python one: it uses only what the package the page
     carries exports, it is offered, and its recording, named as the
     package's experiments name theirs, keeps the order its trials were cued
     in. */
  {
    const unescaped = t => t.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
    const blocks = [...readFileSync(join(HERE, '..', 'docs', 'dev.html'), 'utf8').matchAll(/<pre><code>([\s\S]*?)<\/code><\/pre>/g)]
      .map(m => unescaped(m[1]));
    const cued = blocks.filter(b => b.includes('experiments.cuedTrials('));
    const g0 = messages.length;
    if (cued.length === 1) await link.load({ name: 'my_protocol.js', text: async () => cued[0] });
    const mine = status().loaded.at(-1) || {};
    const ran = mine.path === 'my_protocol.js' ? await call('/api/run', { name: 'my_protocol', tier: 'basic', devices: [U1],
      params: { trials: 2, hold_s: 0.5, note: '', tone_start: 'none', tone_change: 'none', tone_end: 'none' },
      setup: { [U1]: { placement: CHOICES.cpz, subject_id: 'ada' } } }) : { ok: false, body: 'not loaded' };
    if (ran.ok) await until('the guide\'s cued experiment ends', () => after(g0, 'done').some(m => m.run === ran.body.run)
      || after(g0, 'error').some(m => m.run === ran.body.run), 30000);
    const done = ran.ok ? after(g0, 'done').find(m => m.run === ran.body.run) : null;
    const meta = done ? await manifest(done.labels[0]) : {};
    const played = done ? JSON.parse(await read(done.labels[0] + '.events.json')).filter(e => e.kind === 'cue').map(e => e.cond) : [];
    check('the developer guide\'s cued experiment of one\'s own loads as written, using only what the page\'s package exports, and runs: its recording is named as the package names one, says it is my_protocol, and keeps the order its trials were cued in',
      cued.length === 1 && JSON.stringify(mine) === JSON.stringify({ path: 'my_protocol.js', experiments: ['my_protocol'], analyses: [] })
      && done && done.labels.length === 1 && done.labels[0].startsWith('my_') && meta.experiment === 'my_protocol'
      && JSON.stringify([...played].sort()) === JSON.stringify(['go', 'sham']) && JSON.stringify(played) === JSON.stringify(meta.order),
      JSON.stringify([cued.length, mine, ran.ok ? done || after(g0, 'error') : ran.body, meta.experiment, meta.order, played]));
    pkg.experiments.REGISTRY.delete('my_protocol');
  }

  /* A device that drops in a run of several is saved as a dropped link while
     the other carries on, and comes back by itself after. */
  const dr0 = messages.length;
  await call('/api/run', { ...together, params: { ...together.params, seconds: 3 } });
  await until('the short run records on both', () => linkedOf(U1).running === 'baseline' && linkedOf(U2).running === 'baseline');
  // Its recording is armed once it says how far it has got: before that the
  // package is still reading each device's gain, and a drop refuses the run.
  await until('the short run is armed on both', () => after(dr0, 'progress').length > 0);
  await call('/api/marker', { name: 'before the drop' });
  dev2.reach.away = true;
  dev2.drop();
  // The page says the device dropped, as an error about that device. The run's own error would name the run.
  const runError = from => after(from, 'error').filter(m => m.device === undefined);
  await until('the run of several finishes without it', () => after(dr0, 'done').length > 0 || runError(dr0).length > 0, 15000);
  const rd = after(dr0, 'done')[0];
  const [R1, R2] = rd ? rd.labels : [];
  const [RM1, RM2] = rd ? [await manifest(R1), await manifest(R2)] : [{}, {}];
  check('the device that dropped is saved as a dropped link, and the other carried on to the end',
    rd && rd.labels.length === 2 && !runError(dr0).length && RM2.aborted === 'link_lost' && !('aborted' in RM1)
    && RM1.n > RM2.n && (await read(R1 + '.events.json')) === (await read(R2 + '.events.json')),
    `${JSON.stringify(rd)} ${JSON.stringify(runError(dr0))} ${RM1.aborted} ${RM2.aborted} ${RM1.n} ${RM2.n}`);
  dev2.reach.away = false;
  await until('the dropped device comes back by itself', () => linkedOf(U2) && linkedOf(U2).connected && linkedOf(U2).live, 20000);
  const listed = (await call('/api/captures')).body;
  check('both are listed and verified', [L1, L2].every(l => listed.some(c => c.label === l && c.integrity === 'ok')));

  /* The Bluetooth rules hold for each device on its own. */
  const b0 = messages.length;
  dev2.drop();
  await until('the second device\'s drop is said', () => after(b0, 'error').some(m => m.device === U2 && m.text.startsWith('The device dropped out. Reconnecting')));
  check('the first device streams on while the second reconnects', linkedOf(U1).live && linkedOf(U2).state === 'connecting');
  await until('the second device reconnects', () => after(b0, 'note').some(m => m.device === U2 && m.text === 'reconnected') && linkedOf(U2).live, 10000);
  const b1 = messages.length;
  locks.request('intomind-command-center:' + U1, { steal: true }, () => new Promise(() => {})).catch(() => {});
  await until('the first device\'s move is said', () => after(b1, 'error').some(m => m.device === U1 && m.text.startsWith('The device moved to another tab')));
  check('the second device stays here while the first moves', linkedOf(U2).live && linkedOf(U1).link_action === 'Use it here');
  await link.choose(U1);
  await until('the first device is back', () => linkedOf(U1).live);

  /* A device plugged in during a run of several ends its stream there, which
     the package reports once, and is saved whole, saying so, while the
     other carries on. It streams again when the cable is out. */
  const us0 = messages.length;
  await call('/api/run', { ...together, params: { ...together.params, seconds: 3 } });
  await until('the run records on both', () => linkedOf(U1).running === 'baseline' && linkedOf(U2).running === 'baseline');
  await sleep(500);
  dev2.s.usb = true;
  await until('the second device on USB power is said', () => after(us0, 'error').some(m => m.device === U2 && m.text.startsWith('The device was plugged in')), 8000);
  check('the run carries on with the first device, which streams on while the second is plugged in, and says so in its state',
    status().runs.length === 1 && linkedOf(U1).running === 'baseline' && linkedOf(U1).live && !linkedOf(U2).live && !dev2.s.streaming
    && linkedOf(U2).state === 'plugged in' && linkedOf(U1).state === 'streaming', JSON.stringify([status().runs, linkedOf(U2).state]));
  await until('the run finishes', () => after(us0, 'done').length > 0 || runError(us0).length > 0, 15000);
  const ud = after(us0, 'done')[0];
  const [Q1, Q2] = ud ? ud.labels : [];
  const [QM1, QM2] = ud ? [await manifest(Q1), await manifest(Q2)] : [{}, {}];
  check('the device on USB power is saved whole and says its stream ended there, and the other carried on to the end',
    ud && ud.labels.length === 2 && !runError(us0).length && QM2.ended_by_usb === true && !('aborted' in QM2) && !('ended_by_usb' in QM1)
    && QM2.n > 0 && QM1.n > QM2.n && (await call('/api/captures')).body.some(c => c.label === Q2 && c.integrity === 'ok' && c.ended_by_usb === true),
    `${JSON.stringify(ud)} ${JSON.stringify(runError(us0))} ${QM1.n} ${QM2.n} ${QM2.ended_by_usb} ${QM2.aborted}`);
  dev2.s.usb = false;
  await until('the second device streams again when the cable is out', () => linkedOf(U2).live && dev2.s.streaming, 8000);
  check('out of the plugged-in state once the cable is out', linkedOf(U2).state === 'streaming', linkedOf(U2).state);

  /* A device that drives a bias electrode: its bias is a control of its
     profile, set with the stream paused for it and shown as this page set
     it, and its output read for the Advanced lens, each named by its device. */
  const U3 = 'stand-in-3';
  const dev3 = standIn({ id: U3, hw: 'c0c1c2c3c4c5c6c7', name: "Cy's Red IntoMind One", bias: true });
  offered = dev3.device;
  await link.choose();
  await until('the third device streams', () => linkedOf(U3) && linkedOf(U3).live);
  const c3 = linkedOf(U3).caps;
  check('a device that drives a bias electrode claims it, and its profile offers the bias, changed in Advanced, unknown until set',
    c3.claims.includes('bias_drive') && JSON.stringify(c3.controls.bias) === JSON.stringify({ supported: true, tier: 'advanced', options: ['off', 'on', 'loop_open'], settable: true })
    && linkedOf(U3).actual.bias === null, JSON.stringify([c3.controls.bias, linkedOf(U3).actual.bias]));
  const bias3 = await call('/api/config', { bias: 'on', device: U3 });
  check('its bias is set with the stream paused for it, and shown as this page set it', bias3.ok && bias3.body.applied.bias === 'on'
    && dev3.s.bias === 1 && linkedOf(U3).actual.bias === 'on' && dev3.s.streaming && dev.s.bias === 0, JSON.stringify(bias3.body).slice(0, 160));
  const loud = await call('/api/config', { bias: 'loud', device: U3 });
  check('a bias mode the contract does not define is refused in the library\'s words', loud.status === 409
    && loud.body === "bias mode is off, on or loop open, not \"loud\"", loud.body);
  const diag3 = await call(`/api/bias_diagnostic?device=${U3}`);
  check('its bias output is read from it', diag3.ok && JSON.stringify(diag3.body) === JSON.stringify({ mean_mv: 12, sd_mv: 3, min_mv: 5, max_mv: 20 }), JSON.stringify(diag3.body));
  // The protocol's section 28.3: the reference electrode is not judged, and no bit stands
  // for it. This device drives a bias electrode besides its reference, two
  // electrodes this check never speaks of, and its verdict names exactly
  // the channels it reports, never one more for either.
  const contact3 = await call('/api/contact_check', { device: U3 });
  check('the reference electrode, and the bias electrode, are never among the judged channels',
    contact3.ok && contact3.body.ok && contact3.body.channels.length === c3.channels, JSON.stringify(contact3.body));
  await call('/api/disconnect', { device: U3 });
  clearInterval(dev3.feeder);
  await until('the third device leaves', () => !linkedOf(U3));

  /* A device on firmware 1.4.6, which judges each electrode over 0.512 s
     and reads every bit 0 until its first judgment of a stream, 0.512 s in
     or later: its live contact reads unknown until then, and a contact
     check leaves those samples out, as the package marks them not judged. */
  const U4 = 'stand-in-4';
  const dev4 = standIn({ id: U4, hw: 'd0d1d2d3d4d5d6d7', name: "Di's Gold IntoMind One", patch: 6 });
  offered = dev4.device;
  await link.choose();
  await until('the fourth device streams', () => linkedOf(U4) && linkedOf(U4).live);
  dev4.s.loff = 0b0010;
  const l4 = messages.length;
  const on4 = await call('/api/config', { leadoff: true, device: U4 });
  await until('the fourth device judges contact', () => after(l4, 'data').some(m => m.device === U4 && m.contact.some(x => x !== null)));
  const live4 = after(l4, 'data').filter(m => m.device === U4), first4 = live4.findIndex(m => m.contact.some(x => x !== null));
  check('live contact reads unknown until the device\'s first judgment of the stream, then what it judged',
    on4.ok && first4 > 0 && live4.slice(0, first4).every(m => m.contact.every(x => x === null))
    && live4.slice(first4).every(m => m.contact.join() === 'true,false,true,true'),
    JSON.stringify(live4.map(m => m.contact)));
  await call('/api/config', { leadoff: false, device: U4 });
  const detected4 = dev4.s.detected;
  const c4 = await call('/api/contact_check', { device: U4 });
  check("a contact check leaves out the samples before the device's first judgment, which the package marks not judged",
    c4.ok && c4.body.ok && c4.body.channels.join() === 'true,false,true,true' && dev4.s.detected - detected4 - c4.body.n >= 252,
    JSON.stringify([c4.body, dev4.s.detected - detected4]));
  /* A device that loses a sample starts its block over, so its first
     judgment comes 0.512 s into the stream or later: one that loses a
     sample in every packet through the whole check judges nothing, the
     package marks every sample not judged, and the check says it ended
     before the device's first judgment, as the program says it. */
  const losing = setInterval(() => { if (dev4.s.leadoff) { dev4.s.index += 1; dev4.s.sinceStart = 0; } }, 10);
  const c4lost = await call('/api/contact_check', { device: U4 });
  clearInterval(losing);
  check("a contact check that ends before the device's first judgment, every packet of it after a lost sample, says so in the program's words",
    c4lost.ok && c4lost.body.ok === false && c4lost.body.reason === "the check ended before the device's first judgment, 0.512 s in or later",
    JSON.stringify(c4lost.body));
  /* Firmware 1.4.6 takes the synthetic signal while contact detection is
     on, and detection while the synthetic signal is the source. */
  const syn4 = [await call('/api/config', { leadoff: true, device: U4 }), await call('/api/config', { signal_source: 'synthetic', device: U4 }),
    await call('/api/config', { leadoff: false, device: U4 }), await call('/api/config', { leadoff: true, device: U4 })];
  check('on firmware 1.4.6 the synthetic signal is set with contact detection on, and detection with the synthetic signal the source',
    syn4.every(r => r.ok) && dev4.s.mode === 3 && dev4.s.leadoff, JSON.stringify(syn4.map(r => r.ok ? r.body.applied : r.body)));
  await call('/api/config', { leadoff: false, signal_source: 'normal', device: U4 });
  await call('/api/disconnect', { device: U4 });
  clearInterval(dev4.feeder);
  await until('the fourth device leaves', () => !linkedOf(U4));

  /* An IntoMind One on firmware older than 1.4.6 cannot check electrode
     contact, and the package's profile says so in its leadoff control:
     `supported` false, with `why`, the sentence the package refuses
     detection in. A contact check, and contact detection turned on, are
     refused in that sentence before anything is written, and turning
     detection off is not. */
  const U5 = 'stand-in-5';
  const CANNOT = "This device's firmware (1.4.5) cannot check electrode contact. Update it to 1.4.6 or later.";
  const dev5 = standIn({ id: U5, hw: 'e0e1e2e3e4e5e6e7', name: "Eve's Silver IntoMind One", patch: 5 });
  offered = dev5.device;
  await link.choose();
  await until('the fifth device streams', () => linkedOf(U5) && linkedOf(U5).live);
  const control5 = linkedOf(U5).caps.controls.leadoff;
  const writes5 = dev5.ops.writes.length;
  const c5 = await call('/api/contact_check', { device: U5 });
  const on5 = await call('/api/config', { leadoff: true, device: U5 });
  const sent5 = dev5.ops.writes.slice(writes5);
  check("on firmware that cannot check contact, the status carries the package's sentence in the leadoff control the page shows in place of the check, and a contact check, and contact detection turned on, are refused in it before anything is written",
    control5.supported === false && control5.why === CANNOT && c5.status === 409 && c5.body === CANNOT
    && on5.status === 409 && on5.body === CANNOT && !sent5.includes('stop_stream') && !sent5.includes('set_leadoff')
    && dev5.s.streaming && !dev5.s.leadoff && linkedOf(U5).live, JSON.stringify([control5, c5, on5, sent5]));
  const off5 = await call('/api/config', { leadoff: false, device: U5 });
  check('turning contact detection off there is not refused', off5.ok && off5.body.applied.leadoff === false
    && dev5.ops.writes.slice(writes5).includes('set_leadoff'), JSON.stringify(off5.body).slice(0, 160));
  const w5 = dev5.ops.writes.length;
  await call('/api/disconnect', { device: U5 });
  clearInterval(dev5.feeder);
  await until('the fifth device leaves', () => !linkedOf(U5));
  check('Disconnect asks a device before firmware 1.4.7 to end the link, which it does not know, and the page lets go of it as before',
    dev5.ops.writes.slice(w5).join() === 'stop_stream,disconnect' && dev5.s.ends === 0 && !dev5.server.connected,
    JSON.stringify([dev5.ops.writes.slice(w5), dev5.s.ends]));

  /* A device on firmware 1.4.7 (protocol 1.4). */
  const U6 = 'stand-in-6';
  const SYNTHETIC_CONTACT = 'the device does not generate the synthetic signal while contact detection is on, '
    + 'because detection measures the electrodes and the synthetic signal does not come from them. '
    + 'Turn contact detection off first';
  const CONTACT_SYNTHETIC = 'the device does not check contact while its signal source is the synthetic signal, '
    + 'because a check measures the electrodes and the synthetic signal does not come from them. '
    + 'Choose another signal source first';
  const dev6 = standIn({ id: U6, hw: 'f0f1f2f3f4f5f6f7', name: "Fay's White IntoMind One", patch: 7 });
  offered = dev6.device;
  await link.choose();
  await until('the sixth device streams', () => linkedOf(U6) && linkedOf(U6).live);
  /* It says in each packet whether its lead-off bits are its judgment
     (section 28.3), and its first judgment of a stream comes later than
     0.512 s in when the device has to start its 0.512 s over for a reason
     of its own, which a host cannot see. Its live contact reads unknown until the packet that
     says so, then what it judged; a contact check reads the bits it says
     are its judgment; and one that ends before its first judgment reads
     none of the bits before it as one, and says so. */
  dev6.s.loff = 0b0010;
  dev6.s.failedTurns = 3;
  const l6 = messages.length;
  const on6 = await call('/api/config', { leadoff: true, device: U6 });
  await until('the sixth device judges contact', () => after(l6, 'data').some(m => m.device === U6 && m.contact.some(x => x !== null)), 10000);
  const live6 = after(l6, 'data').filter(m => m.device === U6), first6 = live6.findIndex(m => m.contact.some(x => x !== null));
  check('on firmware 1.4.7, live contact reads unknown until the packet that says it carries the device\'s first judgment, after turns of its detection current that fail, then what it judged',
    on6.ok && first6 > 0 && dev6.s.failedTurns === 0 && live6.slice(0, first6).every(m => m.contact.every(x => x === null))
    && live6.slice(first6).every(m => m.contact.join() === 'true,false,true,true'), JSON.stringify(live6.map(m => m.contact)));
  await call('/api/config', { leadoff: false, device: U6 });
  const c6 = await call('/api/contact_check', { device: U6 });
  dev6.s.failedTurns = 10;
  const c6late = await call('/api/contact_check', { device: U6 });
  dev6.s.failedTurns = 0;
  check("on firmware 1.4.7 a contact check reads the bits the device says are its judgment, and one that ends before its first judgment, after turns of its detection current that fail, reads none before it and says so in the program's words",
    c6.ok && c6.body.ok && c6.body.channels.join() === 'true,false,true,true'
    && c6late.ok && c6late.body.ok === false && c6late.body.reason === "the check ended before the device's first judgment, 0.512 s in or later",
    JSON.stringify([c6.body, c6late.body]));
  /* It generates no synthetic signal while contact detection is on, and
     checks no contact while the synthetic signal is the source (section
     32.2). Each refusal is said in words, and one apply that sets both
     sends detection off before the source and detection on after it. */
  await call('/api/config', { leadoff: true, device: U6 });
  const syn6 = await call('/api/config', { signal_source: 'synthetic', device: U6 });
  check('on firmware 1.4.7 the synthetic signal asked for while contact detection is on is refused in words of its own, and the source stays',
    syn6.status === 409 && syn6.body === SYNTHETIC_CONTACT && dev6.s.mode === 0 && dev6.s.leadoff, syn6.body);
  const both6 = await call('/api/config', { leadoff: false, signal_source: 'synthetic', device: U6 });
  check('one apply that turns contact detection off and chooses the synthetic signal sends detection off first, and both are applied',
    both6.ok && both6.body.applied.leadoff === false && both6.body.applied.signal_source === 'synthetic' && dev6.s.mode === 3 && !dev6.s.leadoff,
    JSON.stringify(both6.body).slice(0, 200));
  const det6 = await call('/api/config', { leadoff: true, device: U6 });
  const chk6 = await call('/api/contact_check', { device: U6 });
  check('on firmware 1.4.7 contact detection turned on, and a contact check, while the synthetic signal is the source are refused in words of their own',
    det6.status === 409 && det6.body === CONTACT_SYNTHETIC && chk6.status === 409 && chk6.body === CONTACT_SYNTHETIC
    && dev6.s.mode === 3 && !dev6.s.leadoff, JSON.stringify([det6, chk6]));
  const back6 = await call('/api/config', { signal_source: 'normal', leadoff: true, device: U6 });
  check('one apply that chooses the electrodes and turns contact detection on sends detection after the source, and both are applied',
    back6.ok && back6.body.applied.signal_source === 'normal' && back6.body.applied.leadoff === true && dev6.s.mode === 0 && dev6.s.leadoff,
    JSON.stringify(back6.body).slice(0, 200));
  await call('/api/config', { leadoff: false, device: U6 });
  /* A prediction whose data flag bit 1 is set, which from firmware 1.4.7
     also follows an output the device made and the host never got
     (section 31.4), says beside it that windows before it are
     missing. */
  await call('/api/predictions', { on: true, device: U6 });
  const p6 = messages.length;
  (await (await dev6.server.getPrimaryService()).getCharacteristic(P.PREDICTIONS)).notify(P.encodePrediction({
    index: 1, deviceTime: 1000n, headSlot: 1, headId: '1112131415161718', outputs: [0.25, 0.5, 0.25],
    windowSamples: 2000, gapInWindow: false, leadoffInWindow: false, dutyReduced: true, inputSource: 0 }));
  await until('the prediction reaches the page', () => after(p6, 'prediction').some(m => m.device === U6), 3000);
  const shown6 = (() => {
    const { type: _t, device: _d, ...prediction } = after(p6, 'prediction').find(m => m.device === U6);
    const file = join(scratch, 'left-out.json');
    writeFileSync(file, JSON.stringify({ scenario: 'device_status', status: { ...status(), linked: [{ ...linkedOf(U6), prediction }] }, routes: {} }));
    return JSON.parse(execFileSync(process.execPath, [join(HERE, 'page_render.js'), file], { encoding: 'utf8' })).predict.html;
  })();
  check('a prediction after windows that are missing says so beside it', shown6.includes('windows before this one are missing')
    && !shown6.includes('skipped'), shown6);
  await call('/api/predictions', { on: false, device: U6 });
  /* Another tab takes it: this tab ends its own hold on the link through
     the browser, and the device is not asked to end the link, which would
     end it for the tab that holds it too. Use it here takes it back. */
  const tw6 = dev6.ops.writes.length, t6 = messages.length;
  locks.request('intomind-command-center:' + U6, { steal: true }, () => new Promise(() => {})).catch(() => {});
  await until('the sixth device\'s move is said', () => after(t6, 'error').some(m => m.device === U6 && m.text.startsWith('The device moved to another tab')));
  await until('its link here is let go', () => !dev6.server.connected);
  check('another tab taking a device on firmware 1.4.7 lets this tab go without asking the device to end the link',
    !dev6.ops.writes.slice(tw6).includes('disconnect') && dev6.s.ends === 0 && linkedOf(U6).link_action === 'Use it here',
    JSON.stringify([dev6.ops.writes.slice(tw6), dev6.s.ends, linkedOf(U6).link_action]));
  await link.choose(U6);
  await until('the sixth device is back here', () => linkedOf(U6).connected && linkedOf(U6).live);
  /* Disconnect asks it to end the link from its own side, and it does
     (section 30). */
  const w6 = dev6.ops.writes.length;
  await call('/api/disconnect', { device: U6 });
  clearInterval(dev6.feeder);
  await until('the sixth device leaves', () => !linkedOf(U6));
  check('Disconnect asks a device on firmware 1.4.7 to end the link, after its stream stops, and the device ends it from its own side',
    dev6.ops.writes.slice(w6).join() === 'stop_stream,disconnect' && dev6.s.ends === 1 && !dev6.server.connected,
    JSON.stringify([dev6.ops.writes.slice(w6), dev6.s.ends]));
  /* Moved to another tab while this tab connects it: this tab ends its own
     hold through the browser, as when another tab takes it, and the device
     is not asked to end the link. */
  const U7 = 'stand-in-7';
  const dev7 = standIn({ id: U7, hw: 'f8f9fafbfcfdfeff', name: "Gus's Black IntoMind One", patch: 7 });
  let letInfo7;
  dev7.s.infoHeld = new Promise(r => { letInfo7 = r; });
  offered = dev7.device;
  const connecting7 = link.choose().then(() => null, e => e.message);
  await until('the seventh device is asked its Device Info', () => dev7.s.infoHeld === null);
  locks.request('intomind-command-center:' + U7, { steal: true }, () => new Promise(() => {})).catch(() => {});
  await sleep(50);
  letInfo7();
  const said7 = await connecting7;
  check('a device on firmware 1.4.7 moved to another tab while this tab connects it is let go without asking it to end the link',
    said7 === 'The device moved to another tab. To use it here, press Use it here.' && !dev7.ops.writes.includes('disconnect')
    && dev7.s.ends === 0 && !dev7.server.connected, JSON.stringify([said7, dev7.ops.writes, dev7.s.ends]));
  await call('/api/disconnect', { device: U7 });
  clearInterval(dev7.feeder);
  await until('the seventh device leaves', () => !linkedOf(U7));

  /* Delete, then let go of each. A controller's input kept beside one
     recording goes with it. */
  const all = (await call('/api/captures')).body.map(c => c.label);
  const inputsFile = await (await root.getDirectoryHandle('captures')).getFileHandle(all[0] + '.inputs.npz', { create: true });
  { const w = await inputsFile.createWritable(); await w.write(new Uint8Array([1, 2, 3])); await w.close(); }
  const del = await call('/api/delete', { labels: all });
  check('delete removes a controller\'s input kept beside a recording, with the rest of it',
    del.ok && del.body.deleted.find(d => d.label === all[0]).files.includes('.inputs.npz')
    && !(await root.getDirectoryHandle('captures')).items.has(all[0] + '.inputs.npz'), JSON.stringify(del.body.deleted[0]));
  check('delete removes every file of each recording, training data among them', del.ok && all.length === 19 && del.body.deleted.length === all.length
    && del.body.deleted.every(d => d.files.length >= 3) && del.body.deleted.find(d => d.label === hs.label).files.includes('.training.json')
    && (await call('/api/captures')).body.length === 0 && !(await root.getDirectoryHandle('captures')).items.has(hs.label + '.training.json'),
    `${all.length} recordings, ${del.body.deleted && del.body.deleted.length} deleted`);
  const off2 = await call('/api/disconnect', { device: U2 });
  check('one device lets go and leaves the list, and the other stays', off2.ok && off2.body.linked.length === 1
    && off2.body.linked[0].device === U1 && linkedOf(U1).live && !linkedOf(U2), JSON.stringify(off2.body.linked).slice(0, 120));
  const off = await call('/api/disconnect', {});
  check('disconnect lets go of the device', off.ok && !off.body.connected && off.body.link_action === 'Connect' && off.body.linked.length === 0);
} catch (e) {
  check('the run through the link', false, e && e.stack || e);
} finally {
  for (const t of timers) clearInterval(t);
  clearInterval(dev.feeder);
  if (typeof dev2 !== 'undefined') clearInterval(dev2.feeder);
  rmSync(scratch, { recursive: true, force: true });
}
console.log(`\n${passed}/${passed + failed} passed`);
process.exit(failed ? 1 : 0);
