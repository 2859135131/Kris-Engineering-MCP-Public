# -*- coding: utf-8 -*-
"""Read Abaqus ODB data without changing the source database (Python 2.7/3).

Run with the Abaqus-supplied interpreter:
    abq2023.bat python extract_odb.py probe --odb CASE/Job-FSI.odb --out OUTPUT
"""
from __future__ import print_function

import argparse
import collections
import csv
import json
import os
import re
import sys
import time

import numpy as np
from abaqusConstants import MISES
from odbAccess import openOdb


def write_json(path, value):
    with open(path, 'w') as stream:
        json.dump(value, stream, indent=2, ensure_ascii=True, allow_nan=False)
        stream.write('\n')


def entity_count(entities):
    if entities is None or not len(entities):
        return 0
    if hasattr(entities[0], 'label'):
        return len(entities)
    return sum(len(group) for group in entities)


def set_inventory(repository):
    result = []
    for name in sorted(repository.keys()):
        region = repository[name]
        result.append({'name': name,
                       'nodes': entity_count(region.nodes),
                       'elements': entity_count(region.elements)})
    return result


def describe_field(field):
    result = {'type': str(field.type),
              'components': list(field.componentLabels),
              'positions': [str(location.position) for location in field.locations],
              'valid_invariants': [str(item) for item in field.validInvariants]}
    blocks = field.bulkDataBlocks
    result['block_count'] = len(blocks)
    if blocks:
        block = blocks[0]
        sample = {'position': str(block.position),
                  'instance': block.instance.name if block.instance is not None else None}
        for key in ('length', 'width', 'numberOfElements', 'baseElementType'):
            try:
                value = getattr(block, key)
                sample[key] = value() if callable(value) else value
            except Exception as exc:
                sample[key + '_error'] = str(exc)
        for key in ('nodeLabels', 'elementLabels', 'integrationPoints'):
            try:
                labels = getattr(block, key)
                sample[key + '_count'] = len(labels)
                sample[key + '_sample'] = [int(item) for item in labels[:16]]
            except Exception as exc:
                sample[key + '_error'] = str(exc)
        result['first_block'] = sample
    return result


def probe(odb):
    result = {'name': odb.name, 'description': odb.description,
              'steps': [], 'instances': [], 'sections': [],
              'assembly_node_sets': set_inventory(odb.rootAssembly.nodeSets),
              'assembly_element_sets': set_inventory(odb.rootAssembly.elementSets)}
    try:
        result['job_data'] = {'version': odb.jobData.version,
                              'precision': str(odb.jobData.precision),
                              'analysis_code': str(odb.jobData.analysisCode)}
    except Exception as exc:
        result['job_data_error'] = str(exc)
    for name in sorted(odb.sections.keys()):
        section = odb.sections[name]
        result['sections'].append({'name': name, 'material': getattr(section, 'material', None)})
    for name in sorted(odb.rootAssembly.instances.keys()):
        instance = odb.rootAssembly.instances[name]
        bounds = [[float('inf'), -float('inf')] for _ in range(3)]
        for node in instance.nodes:
            for axis, coordinate in enumerate(node.coordinates):
                bounds[axis][0] = min(bounds[axis][0], float(coordinate))
                bounds[axis][1] = max(bounds[axis][1], float(coordinate))
        item = {'name': name, 'node_count': len(instance.nodes),
                'element_count': len(instance.elements), 'bounds_xyz': bounds,
                'element_types': dict(collections.Counter(element.type for element in instance.elements)),
                'node_sets': set_inventory(instance.nodeSets),
                'element_sets': set_inventory(instance.elementSets), 'section_assignments': []}
        for assignment in instance.sectionAssignments:
            region = assignment.region
            item['section_assignments'].append({'section': assignment.sectionName,
                                                'region': region.name,
                                                'elements': entity_count(region.elements),
                                                'nodes': entity_count(region.nodes)})
        result['instances'].append(item)
    for step_name in odb.steps.keys():
        step = odb.steps[step_name]
        frames = []
        for index, frame in enumerate(step.frames):
            frames.append({'frame_index': index, 'increment': frame.incrementNumber,
                           'step_time_s': frame.frameValue,
                           'total_time_s': step.totalTime + frame.frameValue,
                           'description': frame.description,
                           'fields': list(frame.fieldOutputs.keys())})
        result['steps'].append({'name': step_name, 'domain': str(step.domain),
                                'total_time_at_start_s': step.totalTime,
                                'time_period_s': step.timePeriod, 'frames': frames})
    nonempty = [(step_name, frame) for step_name in odb.steps.keys()
                for frame in odb.steps[step_name].frames if len(frame.fieldOutputs)]
    if nonempty:
        step_name, frame = nonempty[-1]
        result['last_frame_fields'] = {name: describe_field(frame.fieldOutputs[name])
                                       for name in frame.fieldOutputs.keys()}
        result['last_frame_step'] = step_name
    return result


def mesh_arrays(odb, core_material, clad_material):
    """Flatten instance meshes; all connectivity indices refer to coordinates."""
    instances = sorted(odb.rootAssembly.instances.keys())
    material_names = ['UNASSIGNED'] + sorted(set(
        getattr(odb.sections[name], 'material', 'UNASSIGNED')
        for name in odb.sections.keys()))
    coordinates, node_labels, node_instance = [], [], []
    connectivity, element_labels, element_instance, material_id = [], [], [], []
    element_set_names, element_set_indices = [], []
    node_maps, element_maps = {}, {}
    node_offset, element_offset = 0, 0
    for instance_id, name in enumerate(instances):
        instance = odb.rootAssembly.instances[name]
        nodes = instance.nodes
        elements = instance.elements
        labels_n = np.asarray([node.label for node in nodes], dtype=np.int32)
        labels_e = np.asarray([element.label for element in elements], dtype=np.int32)
        xyz = np.asarray([node.coordinates for node in nodes], dtype=np.float64)
        conn_labels = np.asarray([element.connectivity for element in elements], dtype=np.int32)
        if conn_labels.ndim != 2 or conn_labels.shape[1] != 8:
            raise ValueError('This export requires eight-node hexahedral elements: ' + name)
        map_n = np.empty(int(labels_n.max()) + 1, dtype=np.int32)
        map_n.fill(-1)
        map_n[labels_n] = np.arange(len(labels_n), dtype=np.int32) + node_offset
        map_e = np.empty(int(labels_e.max()) + 1, dtype=np.int32)
        map_e.fill(-1)
        map_e[labels_e] = np.arange(len(labels_e), dtype=np.int32) + element_offset
        node_maps[name], element_maps[name] = map_n, map_e
        conn = map_n[conn_labels]
        if np.any(conn < 0):
            raise ValueError('Element references a missing node: ' + name)
        mat = np.zeros(len(elements), dtype=np.int16)
        for assignment in instance.sectionAssignments:
            material = getattr(odb.sections[assignment.sectionName], 'material', 'UNASSIGNED')
            local_indices = np.asarray([map_e[element.label] - element_offset
                                        for element in assignment.region.elements], dtype=np.int32)
            mat[local_indices] = material_names.index(material)
        for set_name in sorted(instance.elementSets.keys()):
            element_set_names.append(name + '/' + set_name)
            element_set_indices.append(np.asarray([map_e[element.label]
                for element in instance.elementSets[set_name].elements], dtype=np.int32))
        coordinates.append(xyz)
        node_labels.append(labels_n)
        node_instance.append(np.full(len(nodes), instance_id, dtype=np.int16))
        connectivity.append(conn)
        element_labels.append(labels_e)
        element_instance.append(np.full(len(elements), instance_id, dtype=np.int16))
        material_id.append(mat)
        node_offset += len(nodes)
        element_offset += len(elements)
    result = {'coordinates': np.concatenate(coordinates),
              'node_labels': np.concatenate(node_labels),
              'node_instance_id': np.concatenate(node_instance),
              'instance_names': np.asarray(instances, dtype='S128'),
              'connectivity': np.concatenate(connectivity),
              'element_labels': np.concatenate(element_labels),
              'element_instance_id': np.concatenate(element_instance),
              'material_id': np.concatenate(material_id),
              'material_names': np.asarray(material_names, dtype='S128'),
              'element_set_names': np.asarray(element_set_names, dtype='S256')}
    memberships = np.zeros((element_offset, len(element_set_names)), dtype=np.bool_)
    for index, members in enumerate(element_set_indices):
        memberships[members, index] = True
    result['element_set_membership'] = memberships
    for region_name, material in [('core', core_material), ('clad', clad_material)]:
        if material not in material_names:
            raise ValueError('Requested material not found: ' + material)
        element_mask = result['material_id'] == material_names.index(material)
        node_mask = np.zeros(node_offset, dtype=np.bool_)
        node_mask[np.unique(result['connectivity'][element_mask])] = True
        result[region_name + '_element_mask'] = element_mask
        result[region_name + '_node_mask'] = node_mask
    return result, node_maps, element_maps


def bulk_data(block):
    try:
        return np.array(block.data, dtype=np.float64, copy=True)
    except Exception:
        return np.array(block.dataDouble, dtype=np.float64, copy=True)


def nodal_field(field, node_maps, node_count, width):
    values = np.empty((node_count, width), dtype=np.float64)
    values.fill(np.nan)
    for block in field.bulkDataBlocks:
        if str(block.position) != 'NODAL':
            raise ValueError('Requested nodal field has non-nodal values')
        labels = np.asarray(block.nodeLabels, dtype=np.int32)
        data = bulk_data(block).reshape((-1, width))
        indices = node_maps[block.instance.name][labels]
        if len(indices) != len(data) or np.any(indices < 0):
            raise ValueError('Nodal field labels do not match mesh')
        values[indices] = data
    return values[:, 0] if width == 1 else values


def element_scalar(field, element_maps, element_count):
    """Finite arithmetic mean per element; expose counts and IP numbering."""
    sums = np.zeros(element_count, dtype=np.float64)
    counts = np.zeros(element_count, dtype=np.int32)
    ip_numbers = set()
    for block in field.bulkDataBlocks:
        if str(block.position) != 'INTEGRATION_POINT':
            raise ValueError('Requested scalar is not stored at integration points')
        labels = np.asarray(block.elementLabels, dtype=np.int32)
        data = bulk_data(block).reshape(-1)
        if len(labels) != len(data):
            if len(labels) == 0 or len(data) % len(labels):
                raise ValueError('Cannot align integration points with elements')
            labels = np.repeat(labels, len(data) // len(labels))
        indices = element_maps[block.instance.name][labels]
        if np.any(indices < 0):
            raise ValueError('Integration-point field references unknown elements')
        finite = np.isfinite(data)
        sums += np.bincount(indices[finite], weights=data[finite], minlength=element_count)
        counts += np.bincount(indices[finite], minlength=element_count).astype(np.int32)
        if block.integrationPoints is not None:
            ip_numbers.update(int(number) for number in block.integrationPoints)
    values = np.empty(element_count, dtype=np.float64)
    values.fill(np.nan)
    present = counts > 0
    values[present] = sums[present] / counts[present]
    return values, counts, sorted(ip_numbers)


def statistics(values, mask=None):
    subset = values if mask is None else values[mask]
    finite = subset[np.isfinite(subset)]
    return {'total_count': int(subset.size), 'finite_count': int(finite.size),
            'minimum': float(finite.min()) if finite.size else None,
            'maximum': float(finite.max()) if finite.size else None,
            'mean': float(finite.mean()) if finite.size else None}


def temperature_series(odb, arrays, node_maps, output):
    columns = ['step', 'frame_index', 'increment', 'step_time_s', 'total_time_s', 'time_days']
    for region in ('model', 'core', 'clad'):
        columns += [region + suffix for suffix in
                    ('_max_K', '_min_K', '_node_index', '_node_label', '_x', '_y', '_z')]
    rows = []
    with open(output, 'wb' if sys.version_info[0] < 3 else 'w') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for step_name in odb.steps.keys():
            step = odb.steps[step_name]
            for frame_index, frame in enumerate(step.frames):
                if 'NT11' not in frame.fieldOutputs:
                    raise ValueError('NT11 missing at step/frame: %s/%s' % (step_name, frame_index))
                temperature = nodal_field(frame.fieldOutputs['NT11'], node_maps,
                                          len(arrays['node_labels']), 1)
                total_time = step.totalTime + frame.frameValue
                row = {'step': step_name, 'frame_index': frame_index,
                       'increment': frame.incrementNumber, 'step_time_s': frame.frameValue,
                       'total_time_s': total_time, 'time_days': total_time / 86400.0}
                for region in ('model', 'core', 'clad'):
                    mask = np.isfinite(temperature)
                    if region != 'model':
                        mask &= arrays[region + '_node_mask']
                    candidates = np.flatnonzero(mask)
                    if not candidates.size:
                        raise ValueError('No finite nodal temperature for: ' + region)
                    peak_index = int(candidates[np.argmax(temperature[candidates])])
                    row[region + '_max_K'] = float(temperature[peak_index])
                    row[region + '_min_K'] = float(temperature[candidates].min())
                    row[region + '_node_index'] = peak_index
                    row[region + '_node_label'] = int(arrays['node_labels'][peak_index])
                    for axis, letter in enumerate(('x', 'y', 'z')):
                        row[region + '_' + letter] = float(arrays['coordinates'][peak_index, axis])
                writer.writerow(row)
                rows.append(row)
                if frame_index % 10 == 0:
                    print('temperature frames read:', step_name, frame_index)
                    sys.stdout.flush()
    return rows


def extract(odb, output, core_material, clad_material):
    arrays, node_maps, element_maps = mesh_arrays(odb, core_material, clad_material)
    candidates = [(step_name, index, frame) for step_name in odb.steps.keys()
                  for index, frame in enumerate(odb.steps[step_name].frames)
                  if len(frame.fieldOutputs)]
    step_name, frame_index, frame = candidates[-1]
    step = odb.steps[step_name]
    total_time = step.totalTime + frame.frameValue
    summary = {'frame': {'step': step_name, 'frame_index': frame_index,
                         'increment': frame.incrementNumber, 'step_time_s': frame.frameValue,
                         'total_time_s': total_time, 'time_days': total_time / 86400.0},
               'node_count': int(len(arrays['node_labels'])),
               'element_count': int(len(arrays['element_labels'])),
               'materials': list(arrays['material_names'].astype(str)),
               'core_material': core_material, 'clad_material': clad_material,
               'missing_fields': [], 'field_statistics': {}, 'integration_points': {},
               'connectivity': 'Zero-based indices into coordinates; original undeformed mesh',
               'scalar_location': 'Finite arithmetic mean of native integration-point values per element',
               'units': 'Native model units. Time/day and K column names assume this model uses seconds and kelvin.',
               'extra_native_field_names': [name for name in frame.fieldOutputs.keys()
                                            if name.startswith('SDV') and not re.match(r'^SDV\d+$', name)]}
    for field_name, width in [('U', 3), ('NT11', 1)]:
        if field_name not in frame.fieldOutputs:
            summary['missing_fields'].append(field_name)
            continue
        arrays[field_name] = nodal_field(frame.fieldOutputs[field_name], node_maps,
                                         summary['node_count'], width)
        summary['field_statistics'][field_name] = statistics(arrays[field_name])
    scalar_fields = [('mises', frame.fieldOutputs['S'].getScalarField(invariant=MISES))]
    for name in sorted(frame.fieldOutputs.keys()):
        if re.match(r'^SDV\d+$', name):
            scalar_fields.append((name.lower(), frame.fieldOutputs[name]))
    for output_name, field in scalar_fields:
        values, counts, ips = element_scalar(field, element_maps, summary['element_count'])
        arrays[output_name] = values
        arrays[output_name + '_ip_count'] = counts
        summary['integration_points'][output_name] = {'numbers': ips,
            'counts_present': [int(item) for item in np.unique(counts)]}
        summary['field_statistics'][output_name] = {
            'all': statistics(values), 'core': statistics(values, arrays['core_element_mask']),
            'clad': statistics(values, arrays['clad_element_mask'])}
    arrays['frame_time_s'] = np.asarray([total_time], dtype=np.float64)
    arrays['step_time_s'] = np.asarray([frame.frameValue], dtype=np.float64)
    np.savez_compressed(os.path.join(output, 'final_fields.npz'), **arrays)
    write_json(os.path.join(output, 'final_summary.json'), summary)
    print('final_fields.npz saved; starting all-frame temperature extraction')
    sys.stdout.flush()
    rows = temperature_series(odb, arrays, node_maps, os.path.join(output, 'temperature_peaks.csv'))
    summary['temperature_frame_count'] = len(rows)
    summary['last_temperature'] = rows[-1]
    summary['highest_core_temperature_frame'] = max(rows, key=lambda row: row['core_max_K'])
    write_json(os.path.join(output, 'summary.json'), summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['probe', 'extract'])
    parser.add_argument('--odb', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--core-material', default='MEAT')
    parser.add_argument('--clad-material', default='CLAD')
    args = parser.parse_args()
    if not os.path.isdir(args.out):
        os.makedirs(args.out)
    source = os.path.abspath(args.odb)
    before = os.stat(source)
    started = time.time()
    odb = openOdb(path=source, readOnly=True)
    complete = False
    try:
        if args.mode == 'probe':
            result = probe(odb)
            result['source'] = source
            result['source_size'] = before.st_size
            write_json(os.path.join(args.out, 'probe.json'), result)
            print(json.dumps({'source': source, 'steps': [{'name': step['name'],
                              'frame_count': len(step['frames']),
                              'last_time_s': step['frames'][-1]['total_time_s'] if step['frames'] else None}
                              for step in result['steps']],
                              'instances': [{'name': item['name'], 'nodes': item['node_count'],
                                  'elements': item['element_count'], 'types': item['element_types']}
                                  for item in result['instances']],
                              'fields': list(result.get('last_frame_fields', {}).keys()),
                              'elapsed_s': time.time() - started}, ensure_ascii=True))
        else:
            result = extract(odb, args.out, args.core_material, args.clad_material)
            result['source'] = source
            result['source_size'] = before.st_size
            result['elapsed_s'] = time.time() - started
            write_json(os.path.join(args.out, 'summary.json'), result)
            print(json.dumps({'status': 'completed', 'output': os.path.abspath(args.out),
                              'frames': result['temperature_frame_count'],
                              'last_temperature': result['last_temperature'],
                              'elapsed_s': result['elapsed_s']}, ensure_ascii=True))
        complete = True
    finally:
        odb.close()
        after = os.stat(source)
        unchanged = (before.st_size, before.st_mtime) == (after.st_size, after.st_mtime)
        write_json(os.path.join(args.out, 'read_audit.json'), {
            'source': source, 'opened_read_only': True,
            'source_before': {'size': before.st_size, 'mtime': before.st_mtime},
            'source_after': {'size': after.st_size, 'mtime': after.st_mtime},
            'source_file_unchanged': unchanged, 'complete': complete and unchanged,
            'no_analysis_run': True})
        if not unchanged:
            raise RuntimeError('Source ODB metadata changed during read-only extraction')


if __name__ == '__main__':
    main()
