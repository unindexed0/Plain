import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const assets = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), assets);
const { wasm, worker, examples } = assets.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);

async function run(source) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, {
        self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message),
    });
    await self.onmessage({ data: { source, mode: 2, compiler } });
    return messages.at(-1);
}

const example = fs.readFileSync(new URL('../examples/money.eng', import.meta.url), 'utf8');
assert.equal(examples.find(item => item.name === 'money').run, true);
assert.equal((await run(example)).done,
    'latte     9.00 dollars\ncroissant 3.25 dollars\nsubtotal: 12.25 dollars\n'
    + 'discount: 1.83 dollars\ntax: 0.86 dollars\ntotal: 11.28 dollars\n'
    + 'each pays 3.76 dollars, the last one pays 3.76 dollars\n'
    + 'exact: 0.1 + 0.2 is 0.3\n4500.00 euros 500 yen\n11.28\n');

const bounds = 'set debt to 0 dollars - 0.05 dollars.\n'
    + 'say (debt / 2) rounded and then (debt / 2) rounded up and then (debt / 2) rounded down.\n'
    + 'set maximum to 9223372036854775807 yen.\nset offset to 0 yen - 1 yen.\n'
    + 'say the sum of (maximum, 1 yen and offset).\n'
    + 'set minimum to 0 yen - maximum - 1 yen.\nsay minimum.\n';
assert.equal((await run(bounds)).done,
    '-0.03 dollars -0.02 dollars -0.03 dollars\n9223372036854775807 yen\n-9223372036854775808 yen\n');

for (const code of [
    'set high to 92233720368547759.\nsay high dollars.',
    'set maximum to 9223372036854775807 yen.\nsay the sum of (maximum and 1 yen).',
    'set maximum to 9223372036854775807 yen.\nsay maximum + 1 yen.',
    'set maximum to 9223372036854775807 yen.\nsay maximum * 2.',
]) {
    const failure = await run('say "Before".\n' + code + '\nsay "After".');
    assert.equal(failure.out, 'Before\n');
    assert.equal(failure.error, 'line 3: This amount of money is too large.');
}
assert.match((await run('say 1 dollars + 1 euros.')).error, /dollars.*euros|euros.*dollars/);
assert.match((await run('say 1 dollars * 0.5.')).error, /rounded/);
console.log('Money example, integer bounds and signed rounding match native behavior.');
