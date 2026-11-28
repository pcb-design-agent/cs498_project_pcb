"""PCB agent tool functions — standalone, executable implementation.

  lookup_component(query, constraints=None)
  calculate_parameters(circuit, targets)
  create_project(name, directory=None)
  write_schematic(project, components, connections)
  run_erc(project)
  build_pcb(project, outline, layers=2, rules=None)
  place_components(project, constraints=None)
  route_pcb(project, constraints=None)
  fill_zones(project, zones=None)
  run_drc(project, check_schematic=True)
  inspect_design(project, scope="all")
  export_design(project, formats=None)

format:
  component = {"ref":"R1", "symbol":"Device:R", "value":"330",
               "footprint":"Resistor_SMD:R_0805_2012Metric"}
  connections = {"VIN":["J1.1","R1.1"], "GND":["J1.2","R1.2"]}

sources：
https://docs.kicad.org/9.0/en/cli/cli.html
https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/
https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/
https://github.com/freerouting/freerouting/blob/master/docs/command_line_arguments.md
"""
import copy
import csv
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

class Atom(str):
    """An unquoted S-expression token."""


def loads(text):
    stack, root = [], None
    pattern = r';[^\n]*|"(?:\\.|[^"\\])*"|[()]|[^\s()"]+'
    for match in re.finditer(pattern, text):
        token = match.group()
        if token.startswith(';'):
            continue
        if token == '(':
            node = []
            if stack:
                stack[-1].append(node)
            elif root is not None:
                raise ValueError('Multiple S-expression roots')
            else:
                root = node
            stack.append(node)
        elif token == ')':
            if not stack:
                raise ValueError('Unmatched closing parenthesis')
            stack.pop()
        else:
            if not stack:
                raise ValueError('Token outside expression')
            stack[-1].append(json.loads(token) if token.startswith('"') else Atom(token))
    if stack or root is None:
        raise ValueError('Incomplete S-expression')
    return root


def dumps(value):
    if isinstance(value, list):
        return '(' + ' '.join(dumps(item) for item in value) + ')'
    if isinstance(value, Atom):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def children(node, tag):
    return [item for item in node if isinstance(item, list) and item and item[0] == tag]


def child(node, tag, default=None):
    return next(iter(children(node, tag)), default)



TOOL_NAMES = (
    'lookup_component', 'calculate_parameters', 'create_project',
    'write_schematic', 'run_erc', 'build_pcb', 'place_components',
    'route_pcb', 'fill_zones', 'run_drc', 'inspect_design', 'export_design',
)


def _atomic_text(path, text):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=path.suffix)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _json_write(path, data):
    _atomic_text(path, json.dumps(data, indent=2, ensure_ascii=False) + '\n')


def _run(args, timeout=60, accepted=(0,)):
    try:
        result = subprocess.run(
            [str(arg) for arg in args], capture_output=True, text=True,
            timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f'Command timed out after {timeout}s: {args[0]}') from error
    if result.returncode not in accepted:
        raise RuntimeError(
            f'Command failed ({result.returncode}): {args[0]}\n'
            f'{result.stderr[-3000:]}\n{result.stdout[-3000:]}'
        )
    return result


def _pcbnew():
    try:
        import pcbnew
    except ImportError as error:
        raise RuntimeError('Run with KiCad Python: import pcbnew must succeed.') from error
    if not pcbnew.GetBuildVersion().startswith('9.'):
        raise RuntimeError('This implementation targets KiCad 9.x. Other versions need adaptation.')
    import wx
    wx.Log.SetLogLevel(wx.LOG_Warning)
    return pcbnew


def _positive(value, name):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be finite and positive')
    return value


def _q(value):
    return json.dumps(str(value), ensure_ascii=False)


def _passive_spice_value(value):
    token = str(value).strip().replace('Ω', '').replace('µ', 'u').replace('μ', 'u')
    token = token.split()[0].lower() if token else ''
    token = re.sub(r'ohms?$', '', token)
    token = re.sub(r'(?<=[a-z])f$', '', token)
    if re.fullmatch(r'\d+(\.\d+)?[a-z]*', token):
        return token
    return None


def _numeric_pin_sequence(pins):
    numbers = [str(pin['number']) for pin in pins]
    return ' '.join(sorted(numbers, key=lambda number: (not number.isdigit(), int(number) if number.isdigit() else number)))


def _named_pin_sequence(pins, groups):
    found = []
    for aliases in groups:
        number = next((
            str(pin['number']) for pin in pins
            if str(pin.get('name', '')).upper() in aliases or str(pin['number']).upper() in aliases
        ), None)
        if number is None:
            return None
        found.append(number)
    return ' '.join(found)


def _spice_annotation(comp):
    """给原理图实例补上 KiCad 导出 spice 网表时要读的字段。"""
    symbol_name = str(comp.get('symbol', '')).rsplit(':', 1)[-1].upper()
    prefix = re.match(r'[A-Za-z]+', comp['ref']).group(0).upper()
    pins = list(comp.get('pins') or [])
    kind = None
    if prefix in {'R', 'C', 'L'} or symbol_name in {'R', 'C', 'L'}:
        kind = prefix if prefix in {'R', 'C', 'L'} else symbol_name
    elif prefix == 'LED' or 'LED' in symbol_name or prefix == 'D' or symbol_name in {'D', 'DIODE'}:
        kind = 'D'
    elif prefix == 'Q' or symbol_name.startswith('Q_'):
        kind = 'Q'
    if kind in {'R', 'C', 'L'}:
        model = _passive_spice_value(comp.get('value', ''))
        if model is None:
            return {
                'enabled': 'N',
                'reason': f"{comp['ref']} 的值 {comp.get('value')!r} 不能直接用于 ngspice，请改成 330、4.7k、100n 这样的写法",
            }
        return {'enabled': 'Y', 'primitive': kind, 'model': model, 'sequence': _numeric_pin_sequence(pins)}
    if kind == 'D':
        model = 'LED' if prefix == 'LED' or 'LED' in symbol_name else 'DIODE'
        sequence = _named_pin_sequence(pins, [('A', 'ANODE'), ('K', 'C', 'CATHODE')]) or _numeric_pin_sequence(pins)
        return {
            'enabled': 'Y', 'primitive': 'D', 'model': model, 'sequence': sequence,
            'directive': f'.model {model} D(Is=1.5e-14 N=1.9 Rs=4)',
        }
    if kind == 'Q':
        model = 'PNP' if 'PNP' in symbol_name else 'NPN'
        sequence = _named_pin_sequence(pins, [('C', 'COLLECTOR'), ('B', 'BASE'), ('E', 'EMITTER')]) or _numeric_pin_sequence(pins)
        card = 'PNP' if model == 'PNP' else 'NPN'
        return {
            'enabled': 'Y', 'primitive': 'Q', 'model': model, 'sequence': sequence,
            'directive': f'.model {model} {card}(Bf=100 Is=1e-14)',
        }
    return {'enabled': 'N'}


@lru_cache(maxsize=4)
def _library(path, mtime):
    tree = loads(Path(path).read_text(encoding='utf-8'))
    return {symbol[1]: symbol for symbol in children(tree, 'symbol')}


def _resolve_symbol(symbols, name, seen=()):
    if name in seen:
        raise ValueError('Cyclic symbol inheritance')
    own = copy.deepcopy(symbols[name])
    parent = child(own, 'extends')
    if parent:
        base = _resolve_symbol(symbols, parent[1], seen + (name,))
        props = {item[1]: item for item in children(base, 'property')}
        props.update({item[1]: item for item in children(own, 'property')})
        other = [item for item in base[2:] if item[0] != 'property']
        for item in own[2:]:
            if item[0] not in ('extends', 'property'):
                if item[0] != 'symbol':
                    other = [old for old in other if old[0] != item[0]]
                other.append(item)
        own = [Atom('symbol'), name, *props.values(), *other]
    for sub in children(own, 'symbol'):
        suffix = str(sub[1]).rsplit('_', 2)[1:]
        sub[1] = name + '_' + '_'.join(suffix)
    return own


def _pins(symbol):
    pins = []
    for sub in children(symbol, 'symbol'):
        unit, style = map(int, str(sub[1]).rsplit('_', 2)[1:])
        if style not in (0, 1):
            continue
        for pin in children(sub, 'pin'):
            pins.append({
                'number': str(child(pin, 'number')[1]),
                'name': str(child(pin, 'name')[1]),
                'type': str(pin[1]), 'unit': unit,
                'x': float(child(pin, 'at')[1]), 'y': float(child(pin, 'at')[2]),
                'angle': float(child(pin, 'at')[3]),
            })
    return pins


class PCBTools:
    def __init__(self, workspace='pcb_projects', kicad_cli=None,
                 symbol_dir=None, footprint_dir=None, freerouting_jar=None):
        self.workspace = Path(workspace).expanduser().resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.cli = kicad_cli or os.environ.get('KICAD_CLI') or shutil.which('kicad-cli')
        mac = Path('/Applications/KiCad/KiCad.app/Contents')
        if not self.cli and (mac / 'MacOS/kicad-cli').exists():
            self.cli = str(mac / 'MacOS/kicad-cli')
        if not self.cli:
            raise RuntimeError('Install KiCad 9 and set KICAD_CLI if needed.')
        if not _run([self.cli, 'version']).stdout.strip().startswith('9.'):
            raise RuntimeError('Use a KiCad 9.x CLI with this implementation.')
        shared = mac / 'SharedSupport'
        self.symbol_dir = self._libdir(symbol_dir, 'KICAD9_SYMBOL_DIR',
                                      [Path('/usr/share/kicad/symbols'), shared / 'symbols'])
        self.footprint_dir = self._libdir(footprint_dir, 'KICAD9_FOOTPRINT_DIR',
                                        [Path('/usr/share/kicad/footprints'), shared / 'footprints'])
        self.freerouting_jar = freerouting_jar or os.environ.get('FREEROUTING_JAR')
        self.registry = {name: getattr(self, name) for name in TOOL_NAMES}

    @staticmethod
    def _libdir(explicit, env, candidates):
        if explicit or os.environ.get(env):
            candidates = [Path(explicit or os.environ[env]).expanduser()]
        for path in candidates:
            if path.is_dir():
                return path.resolve()
        raise FileNotFoundError(f'Cannot find library directory; set {env}')

    def _project(self, project):
        path = Path(project).expanduser()
        path = (path if path.is_absolute() else self.workspace / path).resolve()
        if not path.is_relative_to(self.workspace):
            raise ValueError('Project must be inside the configured workspace')
        state = json.loads((path / 'agent_state.json').read_text())
        return path, state, path / state['name']

    def _symbol(self, symbol_id):
        library, name = symbol_id.split(':', 1)
        if '/' in library or '\\' in library or library in ('.', '..'):
            raise ValueError('Invalid symbol library name')
        path = self.symbol_dir / (library + '.kicad_sym')
        return _resolve_symbol(_library(str(path), path.stat().st_mtime_ns), name)

    def _board(self, project):
        path, state, base = self._project(project)
        if state.get('board_revision') != state.get('schematic_revision') or not base.with_suffix('.kicad_pcb').exists():
            raise ValueError('PCB is missing or stale; call build_pcb after write_schematic.')
        p = _pcbnew()
        return path, state, base, p.LoadBoard(str(base.with_suffix('.kicad_pcb')))

    @staticmethod
    def _save_board(base, board):
        p = _pcbnew()
        target = base.with_suffix('.kicad_pcb')
        temporary = target.with_name(target.stem + '.pending.kicad_pcb')
        if not p.SaveBoard(str(temporary), board):
            raise RuntimeError('KiCad failed to save PCB')
        os.replace(temporary, target)

    def _netlist(self, base):
        output = base.with_suffix('.net.xml')
        _run([self.cli, 'sch', 'export', 'netlist', '--format', 'kicadxml',
              '-o', output, base.with_suffix('.kicad_sch')])
        return ET.parse(output).getroot()

    # 1. Local symbol/footprint metadata; electrical selection still needs datasheets.
    def lookup_component(self, query, constraints=None):
        constraints = dict(constraints or {})
        allowed = {'library', 'pin_count', 'footprint', 'limit'}
        if set(constraints) - allowed:
            raise ValueError(f'Only metadata filters are supported: {sorted(allowed)}')
        limit = int(constraints.get('limit', 10))
        if not query or not 1 <= limit <= 100:
            raise ValueError('Provide a query and limit between 1 and 100')
        exact = ':' in query
        if exact:
            identifiers = [query]
        else:
            library = constraints.get('library')
            if library and (not re.fullmatch(r'[A-Za-z0-9_.+-]+', library) or library in ('.', '..')):
                raise ValueError('Invalid library name')
            paths = [self.symbol_dir / (library + '.kicad_sym')] if library else sorted(self.symbol_dir.glob('*.kicad_sym'))
            identifiers = []
            for path in paths:
                for name, raw in _library(str(path), path.stat().st_mtime_ns).items():
                    text = ' '.join([name] + [str(x[2]) for x in children(raw, 'property')])
                    if all(token in text.lower() for token in query.lower().split()):
                        identifiers.append(path.stem + ':' + name)
        results = []
        for identifier in identifiers:
            symbol = self._symbol(identifier)
            props = {x[1]: x[2] for x in children(symbol, 'property')}
            pins = _pins(symbol)
            if 'pin_count' in constraints and len({x['number'] for x in pins}) != constraints['pin_count']:
                continue
            footprint = constraints.get('footprint', props.get('Footprint', ''))
            exists = False
            if footprint and ':' in footprint:
                lib, name = footprint.split(':', 1)
                exists = (self.footprint_dir / (lib + '.pretty') / (name + '.kicad_mod')).is_file()
                if 'footprint' in constraints and not exists:
                    continue
            results.append({'symbol': identifier, 'description': props.get('Description', ''),
                            'datasheet_url': props.get('Datasheet', ''), 'pins': pins,
                            'footprint': footprint, 'footprint_exists': exists,
                            'footprint_filters': props.get('ki_fp_filters', '')})
            if len(results) >= limit:
                break
        return {'matches': results, 'scope': 'local KiCad library metadata'}

    # 2. Deterministic calculations, with volts, amperes, ohms and farads.
    def calculate_parameters(self, circuit, targets):
        if circuit == 'led_resistor':
            vin, vf = _positive(targets['vin'], 'vin'), _positive(targets['vf'], 'vf')
            current = _positive(targets['current'], 'current')
            drop = _positive(vin - vf, 'vin - vf')
            return {'resistance_ohm': drop / current, 'resistor_power_w': drop * current}
        if circuit == 'voltage_divider':
            vin = _positive(targets['vin'], 'vin')
            vout = _positive(targets['vout'], 'vout')
            bottom = _positive(targets['r_bottom'], 'r_bottom')
            if vout >= vin:
                raise ValueError('Require 0 < vout < vin')
            return {'r_top_ohm': bottom * (vin / vout - 1), 'r_bottom_ohm': bottom,
                    'unloaded_current_a': vout / bottom}
        if circuit == 'rc_lowpass':
            r = _positive(targets['resistance'], 'resistance')
            c = _positive(targets['capacitance'], 'capacitance')
            return {'cutoff_hz': 1 / (2 * math.pi * r * c), 'time_constant_s': r * c}
        raise ValueError('Supported circuits: led_resistor, voltage_divider, rc_lowpass')

    # 3. New projects never overwrite an existing directory.
    def create_project(self, name, directory=None):
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', name):
            raise ValueError('Use a short alphanumeric project name')
        parent = Path(directory).resolve() if directory else self.workspace
        if not parent.is_relative_to(self.workspace):
            raise ValueError('Directory must be inside workspace')
        path = parent / name
        path.mkdir(parents=True, exist_ok=False)
        state = {'name': name, 'uuid': str(uuid.uuid4())}
        _json_write(path / 'agent_state.json', state)
        _json_write(path / (name + '.kicad_pro'), {'meta': {'filename': name + '.kicad_pro', 'version': 1}})
        return {'project': str(path), 'name': name}

    # 4. Structured components + explicit nets -> real .kicad_sch.
    def write_schematic(self, project, components, connections):
        path, state, base = self._project(project)
        if not components or len(components) > 20:
            raise ValueError('This single-sheet generator supports 1–20 components')
        namespace = uuid.UUID(state['uuid'])
        uid = lambda text: str(uuid.uuid5(namespace, text))
        references, definitions, metadata, directives = set(), {}, [], []
        for index, source in enumerate(components):
            comp = copy.deepcopy(source)
            ref = comp['ref']
            if not re.fullmatch(r'[A-Za-z]+[1-9][0-9]*', ref) or ref in references:
                raise ValueError(f'Invalid or duplicate reference: {ref}')
            references.add(ref)
            symbol = self._symbol(comp['symbol'])
            pins = _pins(symbol)
            if not pins or any(pin['unit'] > 1 for pin in pins):
                raise ValueError(f'{ref}: only single-unit symbols are supported')
            if child(symbol, 'power') is not None:
                raise ValueError('Use explicit net labels; power symbols are not supported by this generator')
            numbers = [pin['number'] for pin in pins]
            if len(numbers) != len(set(numbers)):
                raise ValueError(f'{ref}: stacked duplicate pin numbers need a custom adapter')
            comp.update({'uuid': uid(ref), 'pins': pins,
                         'sch_x': round(float(comp.get('sch_x', 38.1 + index % 4 * 88.9)), 6),
                         'sch_y': round(float(comp.get('sch_y', 38.1 + index // 4 * 50.8)), 6)})
            if any(abs(round(comp[key] / 1.27) * 1.27 - comp[key]) > 1e-5 for key in ('sch_x', 'sch_y')):
                raise ValueError('Schematic positions must be on the 1.27 mm grid')
            comp.setdefault('value', comp['symbol'].split(':', 1)[1])
            comp.setdefault('unconnected', [])
            comp['spice'] = _spice_annotation(comp)
            if comp['spice'].get('directive'):
                directives.append(comp['spice']['directive'])
            embedded = copy.deepcopy(symbol)
            embedded[1] = comp['symbol']
            definitions[comp['symbol']] = dumps(embedded)
            metadata.append(comp)
        endpoints = {comp['ref'] + '.' + pin['number'] for comp in metadata for pin in comp['pins']}
        assignment = {}
        for net, members in connections.items():
            if not net or not re.fullmatch(r'[A-Za-z0-9_+./-]+', net) or not members:
                raise ValueError('Use nonempty ASCII net names and member lists')
            for endpoint in members:
                if endpoint not in endpoints or endpoint in assignment:
                    raise ValueError(f'Unknown or multiply assigned pin: {endpoint}')
                assignment[endpoint] = net
        nc = {comp['ref'] + '.' + str(number) for comp in metadata for number in comp['unconnected']}
        if nc - endpoints or nc & assignment.keys():
            raise ValueError('Invalid unconnected pin declaration')
        if endpoints - assignment.keys() - nc:
            raise ValueError(f'Assign every pin or mark explicitly unconnected: {sorted(endpoints - assignment.keys() - nc)}')
        parts = [f'(kicad_sch (version 20250114) (generator "pcb_agent_tools") '
                 f'(uuid {_q(state["uuid"])}) (paper "A3")',
                 '(lib_symbols ' + '\n'.join(definitions.values()) + ')']
        for comp in metadata:
            ref, x, y = comp['ref'], comp['sch_x'], comp['sch_y']
            props = ''
            values = [('Reference', ref), ('Value', comp['value']), ('Footprint', comp['footprint'])]
            for k, (name, value) in enumerate(values):
                hide = '(hide yes)' if name == 'Footprint' else ''
                props += f'(property {_q(name)} {_q(value)} (at {x + 4} {y + k * 2.54} 0) (effects (font (size 1.27 1.27)) {hide}))'
            spice = comp['spice']
            spice_fields = [('Spice_Netlist_Enabled', spice['enabled'])]
            if spice['enabled'] == 'Y':
                spice_fields.extend([
                    ('Spice_Primitive', spice['primitive']),
                    ('Spice_Model', spice['model']),
                    ('Spice_Node_Sequence', spice['sequence']),
                ])
            for name, value in spice_fields:
                props += f'(property {_q(name)} {_q(value)} (at {x} {y} 0) (effects (font (size 1.27 1.27)) (hide yes)))'
            pins = ''.join(f'(pin {_q(pin["number"])} (uuid {_q(uid(ref + "." + pin["number"]))}))' for pin in comp['pins'])
            parts.append(f'(symbol (lib_id {_q(comp["symbol"])}) (at {x} {y} 0) (unit 1) '
                         f'(exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) '
                         f'(uuid {_q(comp["uuid"])}) {props} {pins} '
                         f'(instances (project {_q(state["name"])} (path {_q("/" + state["uuid"])} '
                         f'(reference {_q(ref)}) (unit 1)))))')
            for pin in comp['pins']:
                endpoint = ref + '.' + pin['number']
                px, py = round(x + pin['x'], 6), round(y - pin['y'], 6)
                if endpoint in nc:
                    parts.append(f'(no_connect (at {px} {py}) (uuid {_q(uid(endpoint + ":nc"))}))')
                    continue
                angle = math.radians(pin['angle'])
                ex, ey = round(px - 2.54 * math.cos(angle), 6), round(py + 2.54 * math.sin(angle), 6)
                parts.append(f'(wire (pts (xy {px} {py}) (xy {ex} {ey})) '
                             f'(stroke (width 0) (type default)) (uuid {_q(uid(endpoint + ":wire"))}))')
                parts.append(f'(global_label {_q(assignment[endpoint])} (shape input) (at {ex} {ey} 0) '
                             f'(effects (font (size 1.27 1.27)) (justify left bottom)) '
                             f'(uuid {_q(uid(endpoint + ":label"))}))')
        for index, directive in enumerate(dict.fromkeys(directives)):
            parts.append(
                f'(text {_q(directive)} (at 254 {10 + index * 2.54} 0) '
                f'(effects (font (size 1.27 1.27))) (uuid {_q(uid("spice:" + directive))}))'
            )
        parts.append('(sheet_instances (path "/" (page "1"))))')
        output = '\n'.join(parts)
        # Have KiCad parse a temporary schematic before committing the update.
        with tempfile.TemporaryDirectory(dir=path) as temp:
            candidate = Path(temp) / (state['name'] + '.kicad_sch')
            candidate.write_text(output, encoding='utf-8')
            _run([self.cli, 'sch', 'export', 'netlist', '--format', 'kicadxml',
                  '-o', Path(temp) / 'verify.xml', candidate])
            parsed = ET.parse(Path(temp) / 'verify.xml').getroot()
            actual = {node.get('ref') + '.' + node.get('pin'): net.get('name')
                      for net in parsed.findall('./nets/net') for node in net.findall('node')}
            for endpoint, net in assignment.items():
                if actual.get(endpoint) != net:
                    raise RuntimeError(f'Schematic connectivity mismatch for {endpoint}: {actual.get(endpoint)} != {net}')
        _atomic_text(base.with_suffix('.kicad_sch'), output)
        for table, kind, libraries, suffix, root in [
            ('sym-lib-table', 'KiCad', {c['symbol'].split(':', 1)[0] for c in metadata}, '.kicad_sym', self.symbol_dir),
            ('fp-lib-table', 'KiCad', {c['footprint'].split(':', 1)[0] for c in metadata}, '.pretty', self.footprint_dir),
        ]:
            head = 'sym_lib_table' if table == 'sym-lib-table' else 'fp_lib_table'
            entries = [f'(lib (name {_q(lib)}) (type {_q(kind)}) (uri {_q(root / (lib + suffix))}) (options "") (descr ""))'
                       for lib in sorted(libraries)]
            _atomic_text(path / table, f'({head} (version 7)\n' + '\n'.join(entries) + ')\n')
        state.update({'components': metadata, 'connections': connections,
                      'schematic_revision': hashlib.sha256(output.encode()).hexdigest()})
        _json_write(path / 'agent_state.json', state)
        return {'schematic': str(base.with_suffix('.kicad_sch')), 'component_count': len(metadata),
                'net_count': len(connections), 'connectivity_verified': True,
                'spice_components': sum(comp['spice']['enabled'] == 'Y' for comp in metadata),
                'spice_skipped': [comp['spice']['reason'] for comp in metadata if comp['spice'].get('reason')]}

    def _check(self, project, kind, parity=True):
        path, state, base = self._project(project)
        if kind == 'drc':
            self._board(project)
        source = base.with_suffix('.kicad_sch' if kind == 'erc' else '.kicad_pcb')
        report = path / (kind + '.json')
        args = [self.cli, 'sch' if kind == 'erc' else 'pcb', kind,
                '--format', 'json', '--exit-code-violations', '-o', report]
        if kind == 'drc' and parity:
            args.append('--schematic-parity')
        result = _run(args + [source], timeout=120, accepted=(0, 5))
        data = json.loads(report.read_text())
        violations = []
        def collect(value):
            if isinstance(value, dict):
                if 'severity' in value and 'description' in value:
                    violations.append(value)
                else:
                    for item in value.values():
                        collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)
        collect(data)
        return {'passed': result.returncode == 0, 'exit_code': result.returncode,
                'error_count': sum(v['severity'] == 'error' for v in violations),
                'warning_count': sum(v['severity'] == 'warning' for v in violations),
                'violations': violations, 'report': str(report)}

    # 5. A violation is feedback, not a subprocess crash (exit status 5).
    def run_erc(self, project):
        return self._check(project, 'erc')

    # 6. Rebuild from KiCad's exported netlist. Old copper/zones are reset.
    def build_pcb(self, project, outline, layers=2, rules=None):
        p = _pcbnew()
        path, state, base = self._project(project)
        if layers != 2:
            raise ValueError('This initial implementation supports two copper layers')
        x, y = float(outline.get('x', 0)), float(outline.get('y', 0))
        width, height = _positive(outline['width'], 'width'), _positive(outline['height'], 'height')
        defaults = {'clearance': 0.2, 'track_width': 0.25, 'via_diameter': 0.8,
                    'via_drill': 0.4, 'edge_clearance': 0.5, 'thickness': 1.6}
        if set(rules or {}) - defaults.keys():
            raise ValueError('Unknown design rule')
        defaults.update(rules or {})
        rules = {key: _positive(value, key) for key, value in defaults.items()}
        if rules['via_drill'] >= rules['via_diameter']:
            raise ValueError('Via drill must be smaller than via diameter')
        tree = self._netlist(base)
        board = p.BOARD()
        board.SetCopperLayerCount(2)
        settings = board.GetDesignSettings()
        settings.SetBoardThickness(p.FromMM(rules['thickness']))
        settings.m_MinClearance = p.FromMM(rules['clearance'])
        settings.m_TrackMinWidth = p.FromMM(rules['track_width'])
        settings.m_CopperEdgeClearance = p.FromMM(rules['edge_clearance'])
        nc = settings.m_NetSettings.GetDefaultNetclass()
        for method, key in [('SetClearance', 'clearance'), ('SetTrackWidth', 'track_width'),
                            ('SetViaDiameter', 'via_diameter'), ('SetViaDrill', 'via_drill')]:
            getattr(nc, method)(p.FromMM(rules[key]))
        pin_nets = {}
        for index, net in enumerate(tree.findall('./nets/net'), 1):
            info = p.NETINFO_ITEM(board, net.get('name'), index)
            board.Add(info)
            for node in net.findall('node'):
                pin_nets[(node.get('ref'), node.get('pin'))] = info
        existing = {}
        if base.with_suffix('.kicad_pcb').exists():
            old = p.LoadBoard(str(base.with_suffix('.kicad_pcb')))
            existing = {fp.GetReference(): (fp.GetPosition(), fp.GetOrientationDegrees(), fp.IsFlipped())
                        for fp in old.GetFootprints()}
        for index, comp in enumerate(state['components']):
            lib, item = comp['footprint'].split(':', 1)
            libdir = (self.footprint_dir / (lib + '.pretty')).resolve()
            if not libdir.is_relative_to(self.footprint_dir) or '/' in item or '\\' in item:
                raise ValueError('Invalid footprint identifier')
            fp = p.FootprintLoad(str(libdir), item)
            if fp is None:
                raise ValueError(f'Footprint not found: {comp["footprint"]}')
            fp.SetReference(comp['ref'])
            fp.SetValue(comp['value'])
            fp.SetFPID(p.LIB_ID(lib, item))
            instance = p.KIID_PATH()
            instance.push_back(p.KIID(state['uuid']))
            instance.push_back(p.KIID(comp['uuid']))
            fp.SetPath(instance)
            board.Add(fp)
            if comp['ref'] in existing:
                pos, rotation, flipped = existing[comp['ref']]
                fp.SetPosition(pos)
                if flipped:
                    fp.Flip(pos, p.FLIP_DIRECTION_LEFT_RIGHT)
                fp.SetOrientationDegrees(rotation)
            else:
                fp.SetPosition(p.VECTOR2I(p.FromMM(x + 5 + index * 10), p.FromMM(y + 5)))
            pads = set()
            for pad in fp.Pads():
                pads.add(pad.GetNumber())
                net = pin_nets.get((comp['ref'], pad.GetNumber()))
                if net is not None:
                    pad.SetNet(net)
            missing = {pin['number'] for pin in comp['pins']} - pads
            if missing:
                raise ValueError(f'{comp["ref"]}: symbol pins missing from footprint: {sorted(missing)}')
        points = [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
        for start, end in zip(points, points[1:] + points[:1]):
            edge = p.PCB_SHAPE()
            edge.SetShape(p.SHAPE_T_SEGMENT)
            edge.SetLayer(p.Edge_Cuts)
            edge.SetStart(p.VECTOR2I(*[p.FromMM(v) for v in start]))
            edge.SetEnd(p.VECTOR2I(*[p.FromMM(v) for v in end]))
            edge.SetWidth(p.FromMM(0.05))
            board.Add(edge)
        pro = {'meta': {'filename': state['name'] + '.kicad_pro', 'version': 1},
               'net_settings': {'meta': {'version': 3}, 'classes': [
                   {'name': 'Default', 'clearance': rules['clearance'], 'track_width': rules['track_width'],
                    'via_diameter': rules['via_diameter'], 'via_drill': rules['via_drill'],
                    'wire_width': 6.0, 'bus_width': 12.0, 'line_style': 0}]}}
        _json_write(base.with_suffix('.kicad_pro'), pro)
        self._save_board(base, board)
        # Explicit minimums also survive reload via a native custom-rule file.
        dr = '(version 1)\n(rule "agent_minimums" '
        dr += f'(constraint clearance (min {rules["clearance"]}mm)) '
        dr += f'(constraint track_width (min {rules["track_width"]}mm)) '
        dr += f'(constraint edge_clearance (min {rules["edge_clearance"]}mm)))\n'
        _atomic_text(base.with_suffix('.kicad_dru'), dr)
        state.update({'board_revision': state['schematic_revision'], 'rules': rules,
                      'outline': {'x': x, 'y': y, 'width': width, 'height': height}})
        _json_write(path / 'agent_state.json', state)
        return {'pcb': str(base.with_suffix('.kicad_pcb')), 'routing_reset': True,
                'footprint_count': len(state['components'])}

    # 7. Explicit placement or deterministic row packing (not analog/RF optimization).
    def place_components(self, project, constraints=None):
        p = _pcbnew()
        path, state, base, board = self._board(project)
        constraints = constraints or {}
        mode = constraints.get('mode', 'explicit')
        if mode not in ('explicit', 'rows'):
            raise ValueError('Placement mode must be explicit or rows')
        margin = _positive(constraints.get('margin', 2), 'margin')
        gap = _positive(constraints.get('gap', 2), 'gap')
        box = state['outline']
        left, top = box['x'] + margin, box['y'] + margin
        right, bottom = box['x'] + box['width'] - margin, box['y'] + box['height'] - margin
        fps = {fp.GetReference(): fp for fp in board.GetFootprints()}
        placements = constraints.get('placements', [])
        if mode == 'rows':
            if placements:
                raise ValueError('rows mode does not accept fixed placements')
            cursor_x, cursor_y, row_height = left, top, 0
            placements = []
            for ref, fp in sorted(fps.items()):
                if fp.IsFlipped():
                    fp.Flip(fp.GetPosition(), p.FLIP_DIRECTION_LEFT_RIGHT)
                fp.SetOrientationDegrees(0)
                bb = fp.GetBoundingBox(False, False)
                w, h = p.ToMM(bb.GetWidth()), p.ToMM(bb.GetHeight())
                if cursor_x + w > right:
                    cursor_x, cursor_y, row_height = left, cursor_y + row_height + gap, 0
                if cursor_x + w > right or cursor_y + h > bottom:
                    raise ValueError('Footprints do not fit; enlarge board or use explicit placement')
                dx = p.ToMM(fp.GetPosition().x - bb.GetX())
                dy = p.ToMM(fp.GetPosition().y - bb.GetY())
                placements.append({'ref': ref, 'x': cursor_x + dx, 'y': cursor_y + dy})
                cursor_x += w + gap
                row_height = max(row_height, h)
        seen = set()
        for entry in placements:
            ref = entry['ref']
            if ref not in fps or ref in seen:
                raise ValueError(f'Unknown or duplicate reference: {ref}')
            seen.add(ref)
            fp = fps[ref]
            side = entry.get('side', 'F.Cu')
            if side not in ('F.Cu', 'B.Cu'):
                raise ValueError('side must be F.Cu or B.Cu')
            if fp.IsFlipped() != (side == 'B.Cu'):
                fp.Flip(fp.GetPosition(), p.FLIP_DIRECTION_LEFT_RIGHT)
            fp.SetOrientationDegrees(float(entry.get('rotation', 0)))
            fp.SetPosition(p.VECTOR2I(p.FromMM(float(entry['x'])), p.FromMM(float(entry['y']))))
            bb = fp.GetBoundingBox(False, False)
            tolerance = 0.00001  # Internal-unit rounding, not an electrical clearance allowance.
            if (p.ToMM(bb.GetX()) < left - tolerance or p.ToMM(bb.GetY()) < top - tolerance or
                    p.ToMM(bb.GetRight()) > right + tolerance or p.ToMM(bb.GetBottom()) > bottom + tolerance):
                raise ValueError(f'{ref}: footprint outside placement margin')
        if not placements:
            raise ValueError('Provide placements or use mode="rows"')
        # Moving parts invalidates previous routing: clear it and invalidate fills.
        removed = len(list(board.GetTracks()))
        for track in list(board.GetTracks()):
            board.Remove(track)
        for zone in board.Zones():
            zone.UnFill()
        self._save_board(base, board)
        return {'placed': len(placements), 'placements': placements, 'removed_tracks_and_vias': removed}

    # 8. Manual polylines or real DSN -> Freerouting -> SES import.
    def route_pcb(self, project, constraints=None):
        p = _pcbnew()
        path, state, base, board = self._board(project)
        constraints = constraints or {}
        mode = constraints.get('mode', 'freerouting')
        removed = 0
        if constraints.get('replace', True):
            for track in list(board.GetTracks()):
                board.Remove(track)
                removed += 1
        if mode == 'manual':
            layers = {'F.Cu': p.F_Cu, 'B.Cu': p.B_Cu}
            nets = {net.GetNetname(): net for net in board.GetNetInfo().NetsByNetcode().values()}
            for track_spec in constraints.get('tracks', []):
                points = track_spec['points']
                if len(points) < 2 or track_spec['net'] not in nets:
                    raise ValueError('Track needs >=2 points and a known net')
                layer = layers[track_spec.get('layer', 'F.Cu')]
                width = _positive(track_spec.get('width', state['rules']['track_width']), 'width')
                for start, end in zip(points, points[1:]):
                    track = p.PCB_TRACK(board)
                    track.SetStart(p.VECTOR2I(*[p.FromMM(float(v)) for v in start]))
                    track.SetEnd(p.VECTOR2I(*[p.FromMM(float(v)) for v in end]))
                    track.SetWidth(p.FromMM(width))
                    track.SetLayer(layer)
                    track.SetNet(nets[track_spec['net']])
                    board.Add(track)
            for via_spec in constraints.get('vias', []):
                if via_spec['net'] not in nets:
                    raise ValueError('Via requires a known net')
                diameter = _positive(via_spec.get('diameter', state['rules']['via_diameter']), 'diameter')
                drill = _positive(via_spec.get('drill', state['rules']['via_drill']), 'drill')
                if drill >= diameter:
                    raise ValueError('Via drill must be smaller than diameter')
                via = p.PCB_VIA(board)
                via.SetPosition(p.VECTOR2I(p.FromMM(float(via_spec['x'])), p.FromMM(float(via_spec['y']))))
                via.SetViaType(p.VIATYPE_THROUGH)
                via.SetLayerPair(p.F_Cu, p.B_Cu)
                via.SetWidth(p.F_Cu, p.FromMM(diameter))
                via.SetWidth(p.B_Cu, p.FromMM(diameter))
                via.SetDrill(p.FromMM(drill))
                via.SetNet(nets[via_spec['net']])
                board.Add(via)
        elif mode == 'freerouting':
            jar = constraints.get('jar') or self.freerouting_jar
            if not jar or not Path(jar).is_file():
                raise FileNotFoundError('Set FREEROUTING_JAR to a real Freerouting JAR file')
            timeout = _positive(constraints.get('timeout', 120), 'timeout')
            passes = int(constraints.get('max_passes', 20))
            if passes <= 0:
                raise ValueError('max_passes must be positive')
            with tempfile.TemporaryDirectory(dir=path) as temp:
                dsn, ses = Path(temp) / 'input.dsn', Path(temp) / 'output.ses'
                if not p.ExportSpecctraDSN(board, str(dsn)):
                    raise RuntimeError('KiCad DSN export failed')
                _run(['java', '-jar', str(Path(jar).resolve()), '-de', dsn, '-do', ses,
                      '--gui.enabled=false', f'--router.autorouter.max_passes={passes}'], timeout=timeout)
                if not ses.is_file() or not ses.stat().st_size:
                    raise RuntimeError('Router produced no session file')
                if not p.ImportSpecctraSES(board, str(ses)):
                    raise RuntimeError('KiCad SES import failed')
        else:
            raise ValueError('Routing mode must be manual or freerouting')
        board.BuildConnectivity()
        if len(board.Zones()):
            if not p.ZONE_FILLER(board).Fill(board.Zones()):
                raise RuntimeError('Zone refill failed after routing')
        self._save_board(base, board)
        return {'mode': mode, 'track_and_via_count': len(list(board.GetTracks())),
                'removed_tracks_and_vias': removed,
                'drc': self.run_drc(project)}

    # 9. Replace all zones explicitly, then use KiCad's actual fill engine.
    def fill_zones(self, project, zones=None):
        p = _pcbnew()
        path, state, base, board = self._board(project)
        if zones is not None:
            for zone in list(board.Zones()):
                board.Remove(zone)
            nets = {net.GetNetname(): net for net in board.GetNetInfo().NetsByNetcode().values()}
            for spec in zones:
                if spec['net'] not in nets or len(spec['points']) < 3:
                    raise ValueError('Zone needs a known net and >=3 polygon points')
                zone = p.ZONE(board)
                zone.SetLayer({'F.Cu': p.F_Cu, 'B.Cu': p.B_Cu}[spec.get('layer', 'B.Cu')])
                zone.SetNet(nets[spec['net']])
                zone.SetLocalClearance(p.FromMM(_positive(spec.get('clearance', state['rules']['clearance']), 'clearance')))
                zone.SetMinThickness(p.FromMM(0.2))
                zone.SetPadConnection(p.ZONE_CONNECTION_THERMAL)
                zone.SetThermalReliefGap(p.FromMM(0.3))
                zone.SetThermalReliefSpokeWidth(p.FromMM(0.3))
                outline = zone.Outline()
                outline.NewOutline()
                for x, y in spec['points']:
                    outline.Append(p.FromMM(float(x)), p.FromMM(float(y)))
                outline.Outline(0).SetClosed(True)
                board.Add(zone)
        board.BuildConnectivity()
        if len(board.Zones()) and not p.ZONE_FILLER(board).Fill(board.Zones()):
            raise RuntimeError('KiCad zone filling failed')
        self._save_board(base, board)
        return {'zone_count': len(board.Zones()), 'pcb': str(base.with_suffix('.kicad_pcb'))}

    # 10. Includes native schematic/board parity checking by default.
    def run_drc(self, project, check_schematic=True):
        return self._check(project, 'drc', parity=check_schematic)

    # 11. Returns actual board coordinates/nets, not guessed state.
    def inspect_design(self, project, scope='all'):
        path, state, base = self._project(project)
        if scope not in ('all', 'schematic', 'pcb'):
            raise ValueError('scope must be all, schematic, or pcb')
        result = {'project': str(path)}
        if scope in ('all', 'schematic'):
            result.update({'components': state.get('components', []), 'connections': state.get('connections', {})})
        if scope in ('all', 'pcb') and base.with_suffix('.kicad_pcb').exists():
            p = _pcbnew()
            board = p.LoadBoard(str(base.with_suffix('.kicad_pcb')))
            result['board_stale'] = state.get('board_revision') != state.get('schematic_revision')
            footprints = []
            for fp in board.GetFootprints():
                pads = []
                for pad in fp.Pads():
                    point = pad.GetPosition()
                    pads.append({'number': pad.GetNumber(), 'net': pad.GetNetname(),
                                 'x': p.ToMM(point.x), 'y': p.ToMM(point.y)})
                point = fp.GetPosition()
                footprints.append({'ref': fp.GetReference(), 'value': fp.GetValue(),
                                   'x': p.ToMM(point.x), 'y': p.ToMM(point.y),
                                   'rotation': fp.GetOrientationDegrees(),
                                   'side': 'B.Cu' if fp.IsFlipped() else 'F.Cu', 'pads': pads})
            result.update({'footprints': footprints, 'zone_count': len(board.Zones()),
                           'track_and_via_count': len(list(board.GetTracks()))})
        return result

    # 12. Preview is always available; manufacturing output requires clean checks.
    def export_design(self, project, formats=None):
        path, state, base = self._project(project)
        formats = formats or ['schematic_svg', 'pcb_svg', 'bom']
        allowed = {'schematic_svg', 'pcb_svg', 'gerber', 'drill', 'bom', 'positions', 'step'}
        if set(formats) - allowed:
            raise ValueError(f'Formats must be in {sorted(allowed)}')
        if set(formats) & {'gerber', 'drill', 'positions'}:
            erc, drc = self.run_erc(project), self.run_drc(project)
            if not erc['passed'] or not drc['passed']:
                return {'exported': False, 'reason': 'Fix ERC/DRC errors and warnings first', 'erc': erc, 'drc': drc}
        if set(formats) - {'schematic_svg', 'bom'}:
            self._board(project)
        # Each invocation uses a fresh directory so old manufacturing files cannot mix in.
        out = Path(tempfile.mkdtemp(prefix='export_', dir=path))
        pcb, sch = base.with_suffix('.kicad_pcb'), base.with_suffix('.kicad_sch')
        for fmt in formats:
            if fmt == 'bom':
                with (out / 'bom.csv').open('w', newline='', encoding='utf-8') as stream:
                    writer = csv.writer(stream)
                    writer.writerow(['Reference', 'Value', 'Footprint'])
                    for comp in state['components']:
                        writer.writerow([comp['ref'], comp['value'], comp['footprint']])
            elif fmt == 'schematic_svg':
                _run([self.cli, 'sch', 'export', 'svg', '-o', str(out) + os.sep, sch])
            elif fmt == 'pcb_svg':
                _run([self.cli, 'pcb', 'export', 'svg', '--mode-single', '--fit-page-to-board',
                      '--exclude-drawing-sheet', '-l', 'F.Cu,F.Silkscreen,Edge.Cuts',
                      '-o', out / 'board.svg', pcb])
            elif fmt == 'gerber':
                _run([self.cli, 'pcb', 'export', 'gerbers', '-o', str(out) + os.sep,
                      '-l', 'F.Cu,B.Cu,F.Mask,B.Mask,F.Paste,B.Paste,F.Silkscreen,B.Silkscreen,Edge.Cuts', pcb])
            elif fmt == 'drill':
                _run([self.cli, 'pcb', 'export', 'drill', '-o', str(out) + os.sep, pcb])
            elif fmt == 'positions':
                _run([self.cli, 'pcb', 'export', 'pos', '--format', 'csv', '--units', 'mm',
                      '-o', out / 'positions.csv', pcb])
            elif fmt == 'step':
                _run([self.cli, 'pcb', 'export', 'step', '-o', out / 'board.step', pcb], timeout=120)
        return {'exported': True, 'directory': str(out), 'files': [str(p) for p in sorted(out.iterdir()) if p.is_file()]}




TOOL_SCHEMAS = json.loads(r'''
[{"name":"lookup_component","description":"Search local KiCad symbol metadata and return pins, footprint and datasheet URL. Electrical suitability is not verified.","input_schema":{"type":"object","properties":{"query":{"type":"string"},"constraints":{"type":"object","properties":{"library":{"type":"string"},"pin_count":{"type":"integer"},"footprint":{"type":"string"},"limit":{"type":"integer","minimum":1,"maximum":100}},"required":[],"additionalProperties":false}},"required":["query"],"additionalProperties":false}},{"name":"calculate_parameters","description":"Compute LED series resistance, unloaded divider values, or RC low-pass cutoff. Units: V, A, ohm, F.","input_schema":{"type":"object","properties":{"circuit":{"type":"string","enum":["led_resistor","voltage_divider","rc_lowpass"]},"targets":{"type":"object","additionalProperties":{"type":"number"}}},"required":["circuit","targets"],"additionalProperties":false}},{"name":"create_project","description":"Create a new project directory; refuses overwriting an existing directory.","input_schema":{"type":"object","properties":{"name":{"type":"string"},"directory":{"type":"string"}},"required":["name"],"additionalProperties":false}},{"name":"write_schematic","description":"Generate or replace a single-sheet schematic from components and explicit net endpoint lists, e.g. R1.1. Invalidate prior PCB revision.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"components":{"type":"array","items":{"type":"object","properties":{"ref":{"type":"string"},"symbol":{"type":"string"},"footprint":{"type":"string"},"value":{"type":"string"},"sch_x":{"type":"number"},"sch_y":{"type":"number"},"unconnected":{"type":"array","items":{"type":"string"},"minItems":0}},"required":["ref","symbol","footprint"],"additionalProperties":false},"minItems":1},"connections":{"type":"object","additionalProperties":{"type":"array","items":{"type":"string"},"minItems":1}}},"required":["project","components","connections"],"additionalProperties":false}},{"name":"run_erc","description":"Run native schematic ERC and return detailed violations; exit code 5 is normal violation feedback.","input_schema":{"type":"object","properties":{"project":{"type":"string"}},"required":["project"],"additionalProperties":false}},{"name":"build_pcb","description":"Rebuild a rectangular two-layer PCB from the schematic. Preserve reference positions where possible; reset copper and zones.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"outline":{"type":"object","properties":{"x":{"type":"number"},"y":{"type":"number"},"width":{"type":"number"},"height":{"type":"number"}},"required":["width","height"],"additionalProperties":false},"layers":{"type":"integer","enum":[2]},"rules":{"type":"object","properties":{"clearance":{"type":"number"},"track_width":{"type":"number"},"via_diameter":{"type":"number"},"via_drill":{"type":"number"},"edge_clearance":{"type":"number"},"thickness":{"type":"number"}},"required":[],"additionalProperties":false}},"required":["project","outline"],"additionalProperties":false}},{"name":"place_components","description":"Place explicitly or use simple row packing. Clears existing routing and invalidates zone fills.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"constraints":{"type":"object","properties":{"mode":{"type":"string","enum":["explicit","rows"]},"margin":{"type":"number"},"gap":{"type":"number"},"placements":{"type":"array","items":{"type":"object","properties":{"ref":{"type":"string"},"x":{"type":"number"},"y":{"type":"number"},"rotation":{"type":"number"},"side":{"type":"string","enum":["F.Cu","B.Cu"]}},"required":["ref","x","y"],"additionalProperties":false},"minItems":0}},"required":[],"additionalProperties":false}},"required":["project"],"additionalProperties":false}},{"name":"route_pcb","description":"Route with a configured local Freerouting JAR, or write explicit tracks/vias. Replaces existing routing by default, refills zones and runs DRC.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"constraints":{"type":"object","properties":{"mode":{"type":"string","enum":["freerouting","manual"]},"replace":{"type":"boolean"},"jar":{"type":"string"},"timeout":{"type":"number"},"max_passes":{"type":"integer","minimum":1},"tracks":{"type":"array","items":{"type":"object","properties":{"net":{"type":"string"},"points":{"type":"array","items":{"type":"array","items":{"type":"number"},"minItems":2,"maxItems":2},"minItems":2},"width":{"type":"number"},"layer":{"type":"string","enum":["F.Cu","B.Cu"]}},"required":["net","points"],"additionalProperties":false},"minItems":0},"vias":{"type":"array","items":{"type":"object","properties":{"net":{"type":"string"},"x":{"type":"number"},"y":{"type":"number"},"diameter":{"type":"number"},"drill":{"type":"number"}},"required":["net","x","y"],"additionalProperties":false},"minItems":0}},"required":[],"additionalProperties":false}},"required":["project"],"additionalProperties":false}},{"name":"fill_zones","description":"Replace all copper zones with specified polygons and fill using KiCad. Omit zones to refill current zones.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"zones":{"type":"array","items":{"type":"object","properties":{"net":{"type":"string"},"points":{"type":"array","items":{"type":"array","items":{"type":"number"},"minItems":2,"maxItems":2},"minItems":3},"layer":{"type":"string","enum":["F.Cu","B.Cu"]},"clearance":{"type":"number"}},"required":["net","points"],"additionalProperties":false},"minItems":0}},"required":["project"],"additionalProperties":false}},{"name":"run_drc","description":"Run native board DRC, including schematic parity by default. Returns violations for repair.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"check_schematic":{"type":"boolean"}},"required":["project"],"additionalProperties":false}},{"name":"inspect_design","description":"Read schematic design state and actual PCB footprint/pad coordinates and nets. Coordinates are mm.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"scope":{"type":"string","enum":["all","schematic","pcb"]}},"required":["project"],"additionalProperties":false}},{"name":"export_design","description":"Export previews, BOM, STEP or manufacturing files. Gerber/drill/positions require no ERC/DRC violations.","input_schema":{"type":"object","properties":{"project":{"type":"string"},"formats":{"type":"array","items":{"type":"string","enum":["schematic_svg","pcb_svg","gerber","drill","bom","positions","step"]},"minItems":1}},"required":["project"],"additionalProperties":false}}]
''')


class KiCadToolBridge:
    def __init__(self, kicad_python, workspace, environment=None):
        self.python = str(Path(kicad_python).expanduser().resolve())
        self.workspace = str(Path(workspace).expanduser().resolve())
        self.script = Path(__file__).resolve()
        self.environment = dict(environment or {})
        self.tool_definitions = TOOL_SCHEMAS
        self.allowed = {tool['name'] for tool in self.tool_definitions}

    def call(self, name, arguments):
        if name not in self.allowed:
            raise ValueError('Unknown tool name')
        env = os.environ.copy()
        env.update(self.environment)
        env['PCB_WORKSPACE'] = self.workspace
        timeout = float(arguments.get('constraints', {}).get('timeout', 120)) + 60
        result = subprocess.run(
            [self.python, str(self.script)],
            input=json.dumps({'name': name, 'arguments': arguments}),
            text=True, capture_output=True, timeout=timeout, env=env,
        )
        if result.returncode:
            raise RuntimeError(result.stderr[-3000:])
        return json.loads(result.stdout)


def run_demo():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', default='projects')
    parser.add_argument('--name', default='led_demo')
    parser.add_argument('--autoroute', action='store_true')
    args = parser.parse_args()
    tools = PCBTools(args.workspace)
    project = tools.create_project(args.name)['project']
    components = [
        {'ref': 'J1', 'symbol': 'Connector_Generic:Conn_01x02', 'value': '5V_IN',
         'footprint': 'Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical'},
        {'ref': 'R1', 'symbol': 'Device:R', 'value': '330',
         'footprint': 'Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P10.16mm_Horizontal'},
        {'ref': 'D1', 'symbol': 'Device:LED', 'value': 'LED',
         'footprint': 'LED_THT:LED_D5.0mm'},
    ]
    nets = {'VIN': ['J1.1', 'R1.1'], 'LED_A': ['R1.2', 'D1.2'], 'GND': ['J1.2', 'D1.1']}
    tools.write_schematic(project, components, nets)
    erc = tools.run_erc(project)
    tools.build_pcb(project, {'width': 50, 'height': 25})
    tools.place_components(project, {'placements': [
        {'ref': 'J1', 'x': 10, 'y': 10},
        {'ref': 'R1', 'x': 20, 'y': 10},
        {'ref': 'D1', 'x': 35, 'y': 10},
    ]})
    if args.autoroute:
        route = tools.route_pcb(project, {'mode': 'freerouting', 'timeout': 120})
    else:
        route = tools.route_pcb(project, {'mode': 'manual', 'tracks': [
            {'net': 'VIN', 'points': [[10, 10], [20, 10]]},
            {'net': 'LED_A', 'points': [[30.16, 10], [30.16, 5], [37.54, 5], [37.54, 10]]},
            {'net': 'GND', 'points': [[10, 12.54], [10, 20], [35, 20], [35, 10]]},
        ]})
    tools.fill_zones(project, [{'net': 'GND', 'layer': 'B.Cu',
                               'points': [[1, 1], [49, 1], [49, 24], [1, 24]]}])
    drc = tools.run_drc(project)
    exports = tools.export_design(project, ['schematic_svg', 'pcb_svg', 'bom', 'gerber', 'drill', 'positions'])
    result = {'project': project, 'erc': erc, 'drc': drc, 'routing_mode': route['mode'], 'exports': exports}
    print(json.dumps(result, indent=2))




if __name__ == '__main__':
    import sys
    if '--demo' in sys.argv:
        sys.argv.remove('--demo')
        run_demo()
    else:
        import sys
        # JSON over stdin/stdout: {"name": "run_erc", "arguments": {"project": "demo"}}.
        try:
            request = json.load(sys.stdin)
            tools = PCBTools(workspace=os.environ.get('PCB_WORKSPACE', 'pcb_projects'))
            if request['name'] not in tools.registry:
                raise ValueError('Unknown tool name')
            output = {'ok': True, 'result': tools.registry[request['name']](**request.get('arguments', {}))}
        except Exception as error:
            output = {'ok': False, 'error': str(error), 'error_type': type(error).__name__}
        print(json.dumps(output, ensure_ascii=False))
