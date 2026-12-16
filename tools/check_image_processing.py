"""From repo root: PLAIN_RUST=/path/to/plain CHROMIUM=/path/to/chromium python tools/check_image_processing.py."""
import base64
import http.cookiejar
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
IMAGE_APP = ROOT / 'examples/optional/images/image-processing.eng'
UPLOAD_APP = ROOT / 'examples/apps/uploads.eng'


def fixtures(folder):
    with Image.new('RGBA', (800, 600)) as im:
        im.paste((20, 40, 60, 128), (400, 0, 800, 600))
        im.save(folder / 'source.png')
    with Image.new('RGB', (800, 600), (40, 80, 160)) as im:
        im.save(folder / 'source.jpg')
    (folder / 'broken.png').write_bytes((folder / 'source.png').read_bytes()[:80])
    (folder / 'broken.jpg').write_bytes((folder / 'source.jpg').read_bytes()[:40])


def assert_image(page, file, width, height, alpha):
    mime = 'png' if file.suffix == '.png' else 'jpeg'
    url = 'data:image/' + mime + ';base64,' + base64.b64encode(file.read_bytes()).decode()
    result = page.evaluate('''async (url) => {
        const image = new Image();
        image.src = url;
        await image.decode();
        const canvas = document.createElement('canvas');
        canvas.width = image.naturalWidth;
        canvas.height = image.naturalHeight;
        const context = canvas.getContext('2d');
        context.drawImage(image, 0, 0);
        return [canvas.width, canvas.height, context.getImageData(0, 0, 1, 1).data[3],
          context.getImageData(canvas.width-1, 0, 1, 1).data[3]];
    }''', url)
    assert result == [width, height, *alpha], result


def verify_transforms(page, cmd, folder, env):
    expected = IMAGE_APP.with_suffix('.expected').read_text()
    actual = subprocess.check_output(cmd, cwd=folder, env=env, text=True, timeout=30)
    assert actual == expected, actual
    assert not (folder / 'must-not-exist.png').exists()
    assert not list(folder.glob('.plain-image-*'))
    for name, (w, h, alpha) in {
            'thumb.png': (200, 150, (0, 128)), 'thumb.jpg': (200, 150, (255, 255)),
            'crop.png': (30, 40, (0, 0)), 'crop.jpg': (30, 40, (255, 255))}.items():
        assert_image(page, folder / name, w, h, alpha)


def verify_uploads(cmd, folder, env):
    with subprocess.Popen(cmd, cwd=folder, env=dict(env, PORT='0', PLAIN_WEB_EXIT_AFTER='20',
                          PLAIN_VALIDATE_IMAGES='1'), stderr=subprocess.PIPE,
                          stdout=subprocess.DEVNULL, text=True) as process:
        try:
            output = process.stderr.readline()
            port = int(output.strip().rsplit(':', 1)[1])
            url = f'http://127.0.0.1:{port}'
            guest = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
            with guest.open(url + '/home', timeout=5) as response:
                token = response.headers['X-Plain-CSRF']
            valid = {'source.png', 'source.jpg'}
            for name in ('source.png', 'broken.png', 'source.jpg', 'broken.jpg'):
                data = (folder / name).read_bytes()
                media = 'image/png' if name.endswith('.png') else 'image/jpeg'
                payload = (
                    '--image-check\r\nContent-Disposition: form-data; name="_back"\r\n\r\n/home\r\n'
                    f'--image-check\r\nContent-Disposition: form-data; name="f-photo"; filename="{name}"\r\n'
                    f'Content-Type: {media}\r\n\r\n'
                ).encode() + data + b'\r\n--image-check--\r\n'
                headers = {'Content-Type': 'multipart/form-data; boundary=image-check', 'X-Plain-CSRF': token}
                try:
                    with guest.open(Request(url + '/tap/save', payload, headers), timeout=5) as response:
                        assert name in valid and response.status == 200
                except HTTPError as error:
                    with error:
                        assert name not in valid and error.code == 400
                        assert b'The uploaded PNG or JPEG could not be decoded.' in error.read()
            assert len(list((folder / '.plain-uploads').glob('*/*'))) == 2
        finally:
            process.terminate()


if __name__ == '__main__':
    env = dict(os.environ, PYTHONPATH=str(ROOT / 'runtime'), PLAIN_PYTHON=sys.executable)
    py = [sys.executable, str(ROOT / 'engc.py')]
    rs = [str(Path(os.environ['PLAIN_RUST']).resolve())]
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv('CHROMIUM') or shutil.which('chromium'))
        page = browser.new_page()
        for name, compiler in [('interpreter', None), ('python-native', py), ('rust-native', rs)]:
            folder = Path(tmp) / name
            folder.mkdir()
            fixtures(folder)
            if compiler:
                transform = folder / 'transform'
                upload = folder / 'upload'
                for source, target in [(IMAGE_APP, transform), (UPLOAD_APP, upload)]:
                    subprocess.run(compiler + ['build', str(source), '-o', str(target)], env=env, check=True)
                commands = [[str(transform)], [str(upload)]]
            else:
                commands = [py + ['run', str(source)] for source in (IMAGE_APP, UPLOAD_APP)]
            verify_transforms(page, commands[0], folder, env)
            verify_uploads(commands[1], folder, env)
            print(f'{name}: 4 independent image decodes, 2 real uploads, 2 corrupt uploads rejected, no partial output')
        browser.close()
