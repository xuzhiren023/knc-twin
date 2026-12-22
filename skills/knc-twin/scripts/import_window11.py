#!/usr/bin/env python3
"""Import S14-33 catalog evidence from the retained calib-w10 staging area.

No card execution. Large captures remain in shared storage; import-native installs
ignored local table copies. Rerun this script to restore them in a new worktree.
"""
import argparse
import copy
import json
import os
import re
import struct
from pathlib import Path

from import_catalog_rows import summarize
from validate_heldout import parse_header
from knc_model import native
from knc_model.util import dump_json

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / 'tests' / 'heldout_native'


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    dump_json(obj, str(path))


def job(path):
    for line in path.read_text().splitlines():
        if line.startswith('{'):
            row = json.loads(line)
            if row.get('job_id'):
                return row['job_id']
    raise ValueError('no card_run job id: ' + str(path))


def measurement(source, kind, results, **extra):
    return dict(schema=native.NATIVE_MEASUREMENT_SCHEMA, job_id=job(source),
                measured_utc='2026-11-16', card_profile='card-7120-measured',
                window=11, kind=kind, results=results, **extra)


def body_kernel(kernel, threads, name, lines=1):
    """Keep the catalog's outer body, including every mask-completion branch."""
    k = copy.deepcopy(kernel)
    insns = k['streams'][0]['instructions']
    end = next(i for i, rec in enumerate(insns)
               if rec['op'] == 'jnz' and rec['ops'] == ['L1_1'])
    start = next(i for i, rec in enumerate(insns) if rec.get('label') == 'L1_1')
    body = insns[start:end + 1]
    k['loop'] = {'label': 'L1_1', 'trip_count': 8}
    k['name'] = name
    k['unit_of_work'] = {'description': 'one catalog body (32 sites)', 'count': 1}
    k['streams'] = []
    for ctx in range(threads):
        records = copy.deepcopy(body)
        for rec in records:
            # The catalog uses a private 1 KiB buffer per sibling. Every
            # instruction has a fixed address in these register/compare rows.
            for operand in rec.get('ops', []):
                if isinstance(operand, dict):
                    rec['addr'] = {'start': 0x40000000 + ctx * 1024 + operand.get('disp', 0), 'stride': 0}
            if rec['op'].startswith('vscatter'):
                rec['lines'] = lines
        k['streams'].append({'context': ctx, 'instructions': records})
    k.pop('provenance', None)
    k.pop('entry', None)
    return k


def parse_catalog(path, index):
    # Parse our own assembly directly: content identity is in git; do not emit
    # additional hashes or provenance artifacts for a catalog import.
    import from_gcc_s as adapter
    from knc_model.asm import parse_gas
    functions, _, data, _ = adapter.parse_file(str(path))
    region, _ = adapter.function_region(functions['char_kernel_%d' % index])
    text, origin = adapter.region_text(region)
    records, _ = parse_gas(text)
    adapter.remap_ids(records, origin)
    return adapter.build_kernel(path.parent.name, records, data, None)


def import_tables(staging, out):
    source = staging / 'out' / 'B-rcp23.out'
    directory = CASES / 'w11-rcp23'
    captures = staging / 'out' / 'rcp23-readable'
    paths = {'vrcp23ps': captures / 'claude-rcp23.bin',
             'vrsqrt23ps': captures / 'claude-rsqrt23.bin'}
    handles = {op: path.open('rb') for op, path in paths.items()}
    def word(op, index):
        handles[op].seek(index * 4)
        return struct.unpack('<I', handles[op].read(4))[0]
    checked, mismatches = 0, 0
    reported = 0
    for line in source.read_text().splitlines():
        match = re.match(r'EXPCHECK (\w+) exp=\d+ sign=\d+ mismatches=(\d+) first_in=(0x\w+) out=(0x\w+)', line)
        if not match:
            continue
        op, count, bits, actual = match.groups()
        # The capture retains the first mismatch of each exponent. These rows
        # all have exactly one mismatch, so no hidden mismatches are discarded.
        if int(count) != 1:
            raise ValueError('cannot verify a multi-mismatch row from first_out alone')
        bits, actual = int(bits, 16), int(actual, 16)
        exponent = ((bits >> 23) & 255) - 127
        parity = exponent & 1
        index = (bits & 0x7fffff) + ((parity << 23) if op == 'vrsqrt23ps' else 0)
        entry = word(op, index)
        shift = -(exponent - parity) // 2 if op == 'vrsqrt23ps' else -exponent
        result = (((entry >> 23) & 255) + shift) << 23 | (entry & 0x7fffff)
        if op == 'vrcp23ps':
            result |= bits & 0x80000000
        checked += 1
        reported += int(count)
        mismatches += result != actual
    summary = re.search(r'EXPCHECK_SUMMARY vrsqrt23ps compared=(\d+) out_of_range=(\d+) mismatches=(\d+)', source.read_text())
    if not summary or int(summary[3]) != reported or checked != 127 or mismatches:
        raise ValueError('host exponent replay did not settle every reported mismatch')
    print('Host exponent replay: %d retained discrepant normal outputs checked with unbiased exponent parity; mismatches=%d. Separately, %s card out-of-range inputs have no retained output and were not host checked.' % (checked, mismatches, summary[2]))
    directory.mkdir(parents=True, exist_ok=True)
    m = measurement(source, 'rcp23-table', [
        {'op': op, 'file': os.path.relpath(path.resolve(), directory),
         'entries': 1 << (24 if op == 'vrsqrt23ps' else 23), 'exponent_scaling_verified': True}
        for op, path in paths.items()])
    m['verification'] = {'host_replayed_reported_mismatches': checked, 'host_mismatches': mismatches,
                         'parity': 'unbiased exponent (biased exponent minus 127)',
                         'card_rsqrt_compared': int(summary[1]), 'card_rsqrt_excluded': int(summary[2]),
                         'scope': 'Host replay checked every retained discrepant normal output: 127 positive exact powers of two with unbiased exponents -126,-124,...,126; zero mismatches using unbiased exponent parity. The separate 127 out-of-range card comparisons have no retained outputs and were not host checked. Other sampled comparisons matched in the card checker; no new card measurement.'}
    write(directory / 'import.json', m)
    imported = native.import_native(str(directory / 'import.json'), None, str(out / 'tables'))
    policy = imported['numerical_policy']
    # The committed import refers to the ignored local copies, whose location
    # is stable across main and worktrees, rather than this checkout's depth.
    for row in m['results']:
        row['file'] = '../../../fixtures/tables/' + policy['reciprocal_tables'][row['op']]['file']
    write(directory / 'import.json', m)
    write(directory / 'numerical-policy.json', policy)
    # Functional held-out capture replay. There is no timing observation for
    # this capture, so it must not enter timing accuracy statistics.
    values = [0x3f800000 | (i * 524287) for i in range(16)]
    expected = {}
    for op, reg in [('vrcp23ps', 'zmm1'), ('vrsqrt23ps', 'zmm2')]:
        expected[reg] = {'u32': [word(op, bits & 0x7fffff) for bits in values]}
    for handle in handles.values():
        handle.close()
    kernel = {'schema': 'knc-twin.kernel/1', 'name': 'window11-reciprocal-capture',
              'unit_of_work': {'description': 'one captured reciprocal pair', 'count': 1},
              'numerical_policy': policy, 'init': {'registers': {'zmm0': {'u32': values}}},
              'expected': {'registers': {'0': expected}}, 'streams': [{'context': 0, 'instructions': [
                  {'op': 'vrcp23ps', 'ops': ['zmm1', 'zmm0']},
                  {'op': 'vrsqrt23ps', 'ops': ['zmm2', 'zmm0']}]}]}
    write(directory / 'kernel.json', kernel)
    write(directory / 'case.json', {'schema': 'knc-twin.heldout-case/3', 'kind': 'compiled_kernel', 'scale': 'core',
          'optional_reciprocal_tables': True,
          'unit': 'captured reciprocal pair (functional validation only)', 'calibrates': [],
          'variants': [{'name': 'captured_words', 'kernel': 'kernel.json', 'calibrates': []}]})
    write(directory / 'measurement.json', {'source_log': '.work/_shared/calib-w10/out/B-rcp23.out',
          'job_id': job(source), 'window': 11, 'per_variant': {'captured_words': None},
          'note': 'Word capture, no native timing. Expected words read from captured binaries; not a timing accuracy row.'})


def import_div10(staging, out):
    import from_gcc_s as adapter
    from knc_model.asm import parse_gas
    base = staging / 'C' / 'div10'
    source = staging / 'out' / 'C1-div10.out'
    functions, _, data, _ = adapter.parse_file(str(base / 'div_rows.s'))
    # This capture uses tab-separated .long directives and a .set alias,
    # neither of which the generic adapter's data reader retains. Recover
    # only these explicit constant definitions from our own compiler output.
    symbol, aliases = None, {}
    for line in (base / 'div_rows.s').read_text().splitlines():
        label = re.fullmatch(r'\s*(\.LC\d+):\s*', line)
        if label:
            symbol = label[1]
            data[symbol] = bytearray()
        directive = re.match(r'\s*\.long\s+(-?\d+)\s*$', line)
        if directive and symbol is not None:
            data[symbol].extend(struct.pack('<I', int(directive[1]) & 0xffffffff))
        alias = re.match(r'\s*\.set\s+(\.LC\d+),\s*(\.LC\d+)\s*$', line)
        if alias:
            aliases[alias[1]] = alias[2]
    for alias, target in aliases.items():
        data[alias] = data[target]
    region, _ = adapter.function_region(functions['div_rows'])
    text, origin = adapter.region_text(region)
    records, _ = parse_gas(text)
    adapter.remap_ids(records, origin)
    template = adapter.build_kernel('div_rows', records, data, None)
    # The adapter seeds read-before-write vector registers with scalar zero.
    # Case inputs require an explicit 512-bit vector representation.
    for register in ('zmm15', 'zmm9'):
        if template['init']['registers'].get(register) == 0:
            template['init']['registers'][register] = {'u32': [0] * 16}
    summaries = [json.loads(line)['summary'] for line in source.read_text().splitlines()
                 if line.startswith('{"summary":')]
    directory = CASES / 'w11-div10'
    variants, measured, results = [], {}, []
    policy = json.loads((CASES / 'w11-rcp23' / 'numerical-policy.json').read_text())
    for row in summaries:
        n, threads = row['n'], row['threads']
        name = 'n%d_t%d' % (n, threads)
        kernel = copy.deepcopy(template)
        kernel.pop('provenance', None)
        kernel['name'] = name
        kernel['numerical_policy'] = policy
        kernel['unit_of_work'] = {'description': 'one 16-row div_rows call', 'count': 1}
        kernel['streams'] = []
        for ctx in range(threads):
            seed = 1234 + 77 * ctx
            b, mult = [], []
            for _ in range(256):
                seed = (seed * 1103515245 + 12345) & 0xffffffff
                b.append(((seed >> 16) - 32768) / 4096)
                seed = (seed * 1103515245 + 12345) & 0xffffffff
                mult.append(0.5 + (seed >> 16) / 65536)
            addr = 0x40000000 + ctx * 0x10000
            stack = 0x7f000000 + ctx * 0x10000
            kernel['init']['memory'].extend([
                {'addr': addr, 'f32': [0] * 256}, {'addr': addr + 4096, 'f32': b},
                {'addr': addr + 8192, 'f32': [0.25 + 0.125 * k for k in range(16)]},
                {'addr': addr + 12288, 'f32': mult}, {'addr': stack + 8, 'u64': [addr + 12288]}])
            kernel['streams'].append({'context': ctx, 'instructions': copy.deepcopy(records),
                'init': {'registers': {'rdi': 16, 'rsi': n, 'rdx': 16, 'rcx': addr, 'r8': addr + 4096,
                                       'r9': addr + 8192, 'rsp': stack}}})
        write(directory / 'kernels' / (name + '.json'), kernel)
        variants.append({'name': name, 'kernel': 'kernels/' + name + '.json', 'threads_per_core': threads, 'calibrates': []})
        measured[name] = row['median_ticks_per_call']
        results.append({'name': name, 'threads_per_core': threads,
                        'ticks_per_unit_per_thread': row['median_ticks_per_call']})
    write(directory / 'case.json', {'schema': 'knc-twin.heldout-case/3', 'kind': 'compiled_kernel', 'scale': 'core',
          'unit': '16-row div_rows call', 'calibrates': [], 'variants': variants})
    write(directory / 'measurement.json', {'source_log': '.work/_shared/calib-w10/out/C1-div10.out',
          'job_id': job(source), 'window': 11, 'per_variant': measured, 'summaries': summaries,
          'input': 'driver.c fill, seed 1234+77*context; LD=16; rows=16; seventh ABI argument at rsp+8'})
    write(directory / 'import.json', measurement(source, 'timing', results))
    native.import_native(str(directory / 'import.json'), None, str(out / 'div10'))
    print('Imported div10 validation-only: %d native summaries.' % len(summaries))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('staging', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--part', choices=['catalogs', 'tables', 'div10'], default='catalogs')
    args = parser.parse_args()
    staging, out = args.staging, args.out
    if args.part == 'tables':
        import_tables(staging, out)
        return
    if args.part == 'div10':
        import_div10(staging, out)
        return
    profile_path = ROOT / 'profiles' / 'core-x100-measured.json'
    profile = json.loads(profile_path.read_text())
    all_rows = []
    scatter = CASES / 'w10-scatter'
    for threads in (1, 2, 4):
        rows = summarize(staging / 'out' / ('B-scatter-t%d.out' % threads))
        write(scatter / ('measurement-t%d.json' % threads), {'schema': 'knc-twin.catalog-rows/1', 'rows': rows})
        all_rows.extend(rows)
    t1 = {r['test']: r['median_ticks_per_execution'] for r in all_rows if r['threads'] == 1}
    per_line = (t1['scatter_scattered.rt'] - t1['scatter_all.rt']) / (32 * 15)
    source = staging / 'out' / 'B-scatter-t1.out'
    m = measurement(source, 'scatter', [{'cycles_per_line': per_line,
        'note': 'window 11; 32 scatter sites/body; (scattered-all)/(32*15), 1 thread only; TSC ticks treated as core cycles (1.232 ticks/ns)'}])
    write(scatter / 'import.json', m)
    imported = native.import_native(str(scatter / 'import.json'), None, str(out / 'scatter'))
    overlay = json.loads((out / 'scatter' / 'overlay-profile.json').read_text())
    profile['parameters'].update(overlay['parameters'])
    profile['parameters']['occupancy.scatter_cycles_per_line']['note'] = (
        'Marginal service cost per additional completion line; first line uses gather/base occupancy. '
        'The shared gather/scatter service may overlap scalar issue (inference).')
    case = {'schema': 'knc-twin.heldout-case/3', 'kind': 'catalog_microbenchmark', 'scale': 'core',
            'description': 'Window 11 scatter: 32 sites/body, each with its mask-completion loop; 1-thread delta calibrates occupancy; siblings validate contention.',
            'unit': '32 scatter sites per body', 'calibrates': ['occupancy.scatter_cycles_per_line'], 'variants': []}
    per_variant = {}
    for row in all_rows:
        name = row['test'].replace('.rt', '') + '_t%d' % row['threads']
        path = scatter / 'kernels' / (name + '.json')
        kernel = parse_catalog(staging / 'B' / 'scatter' / 'kernels.s', 1 if 'scattered' in name else 0)
        write(path, body_kernel(kernel, row['threads'], name, 16 if 'scattered' in name else 1))
        case['variants'].append({'name': name, 'kernel': 'kernels/' + path.name, 'threads_per_core': row['threads'],
                                 'calibrates': ['occupancy.scatter_cycles_per_line'] if row['threads'] == 1 else []})
        per_variant[name] = row['median_ticks_per_execution']
    write(scatter / 'case.json', case)
    write(scatter / 'measurement.json', {'source_log': '.work/_shared/calib-w10/out/B-scatter-t{1,2,4}.out',
          'per_variant': per_variant, 'rows': all_rows, 'clock': 'TSC ticks = core cycles; about 1.232 GHz',
          'derivation': '(t1 scattered - t1 all)/(32*15) = %.15g cycles/line; no sibling fit' % per_line})

    math_rows = []
    for setname, logname, threads, dirname in (
        ('math-lat', 'B-math-lat-t1', 1, 'w11-math-lat'),
        ('math-rt', 'B-math-rt-t4', 4, 'w11-math-rt'),
        ('x87', 'C2-x87-t1', 1, 'w11-x87-t1'),
        ('x87', 'C2-x87-t2', 2, 'w11-x87-t2')):
        base = staging / ('C' if setname == 'x87' else 'B') / setname
        source = staging / 'out' / (logname + '.out')
        rows = summarize(source)
        headers = {r['name']: r for r in parse_header(str(base / 'kernels.h'))}
        directory = CASES / dirname
        variants, measured = [], {}
        for row in rows:
            h = headers[row['test']]
            name = row['test'].replace('.', '_')
            k = body_kernel(parse_catalog(base / 'kernels.s', h['index']), threads, name)
            write(directory / 'kernels' / (name + '.json'), k)
            cal = []
            if setname == 'math-lat' and not row['test'].startswith('stmxcsr'):
                cal = ['latency.vector_long' if row['test'].startswith('vrsqrt') else 'latency.vector_arith']
            variants.append({'name': name, 'kernel': 'kernels/' + name + '.json', 'threads_per_core': threads, 'calibrates': cal})
            measured[name] = row['median_ticks_per_execution']
        write(directory / 'case.json', {'schema': 'knc-twin.heldout-case/3', 'kind': 'catalog_microbenchmark',
              'scale': 'core', 'unit': 'one 32-site catalog body', 'calibrates': sorted({p for v in variants for p in v['calibrates']}), 'variants': variants})
        write(directory / 'measurement.json', {'source_log': '.work/_shared/calib-w10/out/' + source.name,
              'job_id': job(source), 'window': 11, 'per_variant': measured, 'rows': rows})
        m = measurement(source, 'timing', [{'name': r['test'], 'threads_per_core': threads,
                        'ticks_per_unit_per_thread': r['median_ticks_per_execution'] / 32} for r in rows])
        if setname == 'math-lat':
            math_rows = rows
            m['parameters'] = []
            for param, value, note in (
                ('latency.vector_arith', 4, '32-site dependent chains: 128.75..128.82 ticks/body (~4.024..4.026/site); getexp+add pair 257.19/32 minus measured add=4 gives ~4.037; retain 4-cycle class'),
                ('latency.vector_long', 6, 'vrsqrt23ps dependent chain 193.1962/32 = 6.0374 ticks/site; retain 6-cycle class; vlog2ps/vexp223ps unmeasured')):
                m['parameters'].append({'name': param, 'value': value, 'unit': 'cycles', 'note': 'window 11; ' + note})
        write(directory / 'import.json', m)
        native.import_native(str(directory / 'import.json'), None, str(out / dirname))
        if setname == 'math-lat':
            for param in m['parameters']:
                item = profile['parameters'][param['name']]
                if job(source) not in item['source']:
                    item['source'] += '; native job %s: %s' % (job(source), param['note'])
                if param['name'] == 'latency.vector_long':
                    item['applies_to'] = 'permutes, swizzles, vrcp23ps, vrsqrt23ps measured; vlog2ps/vexp223ps remain assumed in this class'
    profile['version'] = '0.3.1'
    profile.setdefault('native_measurement_ids', []).extend([m['job_id'] for m in (
        json.loads((scatter / 'import.json').read_text()), json.loads((CASES / 'w11-math-lat' / 'import.json').read_text()))
        if m['job_id'] not in profile.get('native_measurement_ids', [])])
    profile_path.write_text(json.dumps(profile, indent=2) + '\n', encoding='utf-8')
    print('Imported scatter %.15g cycles/line; math classes remain 4/6; x87 validation only.' % per_line)


if __name__ == '__main__':
    main()
