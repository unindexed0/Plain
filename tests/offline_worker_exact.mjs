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
    return messages;
}

const exact = fs.readFileSync(new URL('../examples/exact.eng', import.meta.url), 'utf8');
assert.equal(examples.find(item => item.name === 'exact').run, true);
assert.equal((await run(exact)).at(-1).done,
    'Decimal numbers: 0.1 + 0.2 is not 0.3, it is a tiny bit more.\n'
    + 'Exact numbers: 0.1 + 0.2 is exactly 0.3.\n'
    + '10% of 1999 is 199.9, rounded: 200\n'
    + 'One third is 1/3, about 0.3333\n'
    + 'Three thirds make 1\nThe parts add up to 1\nexactly one\n'
    + 'From text: 2.5 as a decimal: 2.5\n');

const boundary = 'say 1 exactly / 4611686018427387904.\n'
    + 'say (1 exactly - 3 exactly) / 3.\n'
    + 'say ((1 exactly - 3 exactly) / 3) with 4 decimals.\n'
    + 'say (0 exactly - 2.5 exactly) rounded.\n'
    + 'say (9223372036854775807 exactly / 3) * 3.\n';
assert.equal((await run(boundary)).at(-1).done,
    '0.00000000000000000021684043449710088680149056017398834228515625\n'
    + '-2/3\n-0.6667\n-3\n9223372036854775807\n');

for (const [expression, error] of [
    ['9223372036854775807 exactly + 1', 'This exact number is too large.'],
    ['1 exactly / 0', 'Division by zero.'],
]) {
    const result = (await run('say "Before".\nsay ' + expression + '.\nsay "After".\n')).at(-1);
    assert.equal(result.out, 'Before\n');
    assert.equal(result.error, 'line 2: ' + error);
}
console.log('Exact-number preview passes native examples and boundary regressions.');
