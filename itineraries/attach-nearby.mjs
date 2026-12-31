import {survey} from './nearby.mjs';
import {publish} from './bind-nearby.mjs';

const [source, manifest, target] = process.argv.slice(2);
if (!source || !/^[0-9a-f]{64}$/.test(manifest) || !target)
  throw new Error('Expected SOURCE MANIFEST_SHA256 NEW_TARGET');
console.log(JSON.stringify(await publish(source, target, await survey(source, manifest))));
