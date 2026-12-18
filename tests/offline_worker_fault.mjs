import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const assets = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), assets);
const { wasm, worker } = assets.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));

async function run(source) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, {
        self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message),
    });
    await self.onmessage({ data: { source, mode: 2, compiler } });
    return messages.at(-1);
}

// The checked-in full example additionally reads a file, intentionally not allowed here.
const errors = fs.readFileSync(new URL('../examples/errors.eng', import.meta.url), 'utf8');
const withoutFiles = errors.replace(/^try to read the file .*\nsay "Settings:".*\n/m, '');
assert.notEqual(withoutFiles, errors);
assert.equal((await run(withoutFiles)).done,
    "Age: 34\nSkipped. An age can't be negative, but I got -3.\nAge: 7\n"
    + '100 divided by 10 is 10\n100 divided by 0 does not work: Division by zero.\n100 divided by 5 is 20\n');
assert.match((await run(errors)).error, /offline Run target supports only a subset/);

const typed = `try the following.
  try to fail with "declined" as "payment", and if that fails, fail with the error kind and then the error as "outer".
if something goes wrong
  say the error kind and then ":" and then the error.
that's all.
try to fail with "ordinary", and if that fails, say the error kind.
try to say 9223372036854775807 yen + 1 yen, and if that fails, say the error kind and then the error.
try to say 9223372036854775807 exactly + 1, and if that fails, say the error kind and then the error.
say "Finished.".
`;
assert.equal((await run(typed)).done,
    'outer: payment declined\nfailure\nmoney This amount of money is too large.\n'
    + 'math This exact number is too large.\nFinished.\n');

const uncaught = await run('say "Before".\nfail with "No" and then 3 and then "!".\nsay "Not reached".');
assert.equal(uncaught.out, 'Before\n');
assert.equal(uncaught.error, 'line 2: No 3!');

const limit = await run(`say "Before".
try the following.
  while 1 is 1:
    say "0123456789".
  that's all.
if something goes wrong
  say "Must not catch limit".
that's all.
`);
assert.equal(limit.error, 'The program exceeded the output limit.');
assert.match(limit.out, /^Before\n(?:0123456789\n)+$/);
console.log('Authored errors and arithmetic faults are caught; offline capability and output limits are not.');
