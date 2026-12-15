"""Mirror the manifest and hero to S3. Dry-run by default; --apply enables network writes."""
import argparse
import csv
import io
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
BUCKET = 'ordelo-restaurants'


def original_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, '', ''))


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    with (HERE / 'image_manifest.csv').open(newline='', encoding='utf-8') as f:
        entries = list(csv.DictReader(f))
    keys = [e['s3_key'] for e in entries] + ['chai_menu/hero.jpg']
    if len(set(keys)) != len(keys) or any(not k.startswith('chai_menu/') for k in keys):
        raise ValueError('Invalid or duplicate S3 keys')
    if not args.apply:
        print(f'dry-run: {len(entries)} item images, 1 hero; no downloads or uploads')
        return
    import boto3
    from botocore.exceptions import ClientError
    from PIL import Image
    s3 = boto3.client('s3')
    uploaded = skipped = 0
    for entry in entries + [{'s3_key': 'chai_menu/hero.jpg', 'source_url': None}]:
        key = entry['s3_key']
        try:
            s3.head_object(Bucket=BUCKET, Key=key)
        except ClientError as exc:
            if exc.response.get('Error', {}).get('Code') not in ('404', 'NoSuchKey', 'NotFound'):
                raise
        else:
            skipped += 1
            continue
        if entry['source_url']:
            request = Request(original_url(entry['source_url']), headers={'User-Agent': 'Mozilla/5.0'})
            with urlopen(request, timeout=60) as response:
                data = response.read()
        else:
            with Image.open(HERE / 'assets/hero_original.jpeg') as img:
                img = img.convert('RGB')
                img = img.resize((1920, round(img.height * 1920 / img.width)), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                img.save(output, format='JPEG', quality=82)
                data = output.getvalue()
        s3.put_object(Bucket=BUCKET, Key=key, Body=data, ContentType='image/jpeg',
                      CacheControl='public, max-age=31536000')
        uploaded += 1
    print(f'uploaded={uploaded} skipped_existing={skipped}')


if __name__ == '__main__':
    main()
