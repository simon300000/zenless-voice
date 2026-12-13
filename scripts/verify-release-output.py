"""Verify the complete WAV/metadata set and compare coverage with a prior release."""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import struct
import wave
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--result', type=Path, required=True)
parser.add_argument('--baseline', type=Path, required=True, help='Prior result.json')
parser.add_argument('--version', required=True)
args = parser.parse_args()
root = args.result.resolve()
fields = ['transcription', 'speaker', 'inGameFilename', 'voiceType']


def coverage(rows):
    counts = collections.defaultdict(collections.Counter)
    for row in rows:
        for language in ['all', row['language']]:
            counts[language]['total'] += 1
            for field in fields:
                counts[language][field] += bool(row.get(field, '').strip())
    return dict(counts)


def identity(filename):
    normalized = filename.replace('\\', '/')
    if '/wav/' not in normalized:
        raise ValueError(f'No WAV root in metadata filename: {filename}')
    return normalized.split('/wav/', 1)[1].lower()


old = json.loads(args.baseline.read_text(encoding='utf-8-sig'))
previous_coverage = coverage(old.values())
old_keys = {identity(row['filename']) for row in old.values()}
del old
rows = {}
with (root / 'metadata.jsonl').open(encoding='utf-8') as stream:
    for line in stream:
        row = json.loads(line)
        filename = str(Path(row['filename']).resolve())
        if not Path(filename).is_relative_to(root / 'wav'):
            raise ValueError(f'Metadata path escapes the new WAV tree: {filename}')
        if filename in rows:
            raise ValueError(f'Duplicate metadata filename: {filename}')
        rows[filename] = row
actual = {str(path.resolve()) for path in (root / 'wav').rglob('*.wav')}
if actual != rows.keys():
    raise ValueError(f'WAV/metadata sets differ: metadata-only={len(rows.keys()-actual)}, WAV-only={len(actual-rows.keys())}')


def verify(filename):
    path = Path(filename)
    size = path.stat().st_size
    with path.open('rb') as stream:
        header = stream.read(12)
    if header[:4] != b'RIFF' or header[8:12] != b'WAVE' or struct.unpack('<I', header[4:8])[0] + 8 != size:
        raise ValueError(f'Invalid or truncated WAV: {filename}')
    with wave.open(filename, 'rb') as stream:
        frames, rate, channels, width = stream.getnframes(), stream.getframerate(), stream.getnchannels(), stream.getsampwidth()
        if rate <= 0 or channels <= 0 or width != 2:
            raise ValueError(f'Invalid PCM format: {filename}')
        if frames:
            stream.setpos(frames - 1)
            if len(stream.readframes(1)) != width * channels:
                raise ValueError(f'Truncated PCM frames: {filename}')
    return {'path': path.relative_to(root).as_posix(), 'bytes': size, 'frames': frames, 'sampleRate': rate, 'channels': channels}


wav_bytes, empty = 0, 0
duration = collections.Counter()
inventory_digest = hashlib.sha256()
with (root / 'wav-inventory.jsonl').open('w', encoding='utf-8', newline='\n') as inventory, concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
    filenames = sorted(rows)
    for start in range(0, len(filenames), 2048):
        batch = filenames[start:start + 2048]
        for filename, item in zip(batch, pool.map(verify, batch)):
            wav_bytes += item['bytes']
            empty += item['frames'] == 0
            duration[rows[filename]['language']] += item['frames'] / item['sampleRate']
            line = json.dumps(item, sort_keys=True) + '\n'
            inventory.write(line)
            inventory_digest.update(line.encode())
        if start % 49152 == 0:
            print(f'Validated {start + len(batch)}/{len(filenames)} WAVs', flush=True)

new_keys = {identity(row['filename']) for row in rows.values()}
report = {
    'version': args.version, 'baselinePath': str(args.baseline.resolve()),
    'previousCoverage': previous_coverage, 'currentCoverage': coverage(rows.values()),
    'audioSetComparison': {'sharedRelativePaths': len(old_keys & new_keys), 'newRelativePaths': len(new_keys-old_keys), 'oldOnlyRelativePaths': len(old_keys-new_keys)},
    'validation': {'wavFiles': len(actual), 'wavBytes': wav_bytes, 'emptyAudio': empty,
                   'missingFiles': 0, 'duplicateFilenames': 0, 'invalidWavHeaders': 0,
                   'durationHoursByLanguage': {key: value/3600 for key, value in duration.items()},
                   'metadataSha256': hashlib.sha256((root/'metadata.jsonl').read_bytes()).hexdigest(),
                   'wavInventorySha256': inventory_digest.hexdigest()}
}
(root / 'coverage-report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
print(json.dumps(report, indent=2), flush=True)
