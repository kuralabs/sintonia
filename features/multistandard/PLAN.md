# Multi-standard support: plugin API

Status: **implemented** on `features/multistandard` (see
[Implementation notes](#implementation-notes)). Target: Sintonía 1.1.

Sintonía 1.0 supports ISDB-T (ISDB-Tb, 6 MHz) only, because that is the
broadcast we can receive and test. This plan makes the broadcast standard
a plugin: the core (tuners, streams, transcoding, the UI) knows nothing
about any one standard, and each standard is a class registered through an
entry point. ISDB-T becomes the first plugin, with behaviour unchanged.

Other standards may then be added by us or by others, as "supported but
untested" until someone with the broadcast confirms them, ideally with a
recorded capture for the tests.

## Goals

- A clean core: no ISDB-T knowledge outside `sintonia/standards/isdbt.py`
  and the shared DVB layer.
- One plugin per standard, configured from TOML, discovered through the
  `sintonia.standards` entry point group. Built-in standards register the
  same way as third-party ones.
- 1.0 configurations keep working unchanged.
- ISDB-T behaviour stays byte-for-byte the same: scan output, numbering,
  tuning, the API.

Not goals, for now: network tuners (HDHomeRun, SAT>IP), which are a
separate "source" axis; several standards in one configuration (left
possible, see [Later](#later)).

## Which standards, in order

1. **DVB-T / DVB-T2**: closest to ISDB-T. ISDB's service information is
   derived from DVB (NIT, SDT); numbers come from the logical channel
   number descriptor; 7 or 8 MHz channels; T2 adds a PLP.
2. **ATSC 1.0**: PSIP (TVCT major.minor numbers), 8VSB, MPEG-2 and AC-3.
3. Not worth it now: ATSC 3.0 (IP-based, different stack), Japanese
   ISDB-T (B-CAS), DTMB, DVB-S2 and DVB-C (possible later through
   `tune()` overrides).

## Configuration

```toml
standard = 'isdbt'            # optional; 'isdbt' when absent

[standards.isdbt]             # optional; the standard's own options
region = 'americas'
oneseg = false

[[channels]]
number = '6.1'
name = 'CANAL 6 HD'
frequency = 521142857         # core field
service_id = 19232            # core field
bandwidth = 6000000           # ISDB-T field (its channel schema)
```

Names are lowercase letters and digits (`isdbt`, `dvbt2`, `atsc`): no
hyphens, so they work as TOML keys and entry point names without quoting.

Validation happens in two passes:

1. **Core pass.** The core validates its own sections. `standard` must
   name an installed plugin; `standards` must be a table of tables whose
   keys are installed plugin names. Each channel's core fields are checked
   and other fields are allowed through.
2. **Plugin pass.** The selected standard validates `[standards.<name>]`
   against its `schema`, and each channel's extra fields against its
   `channel_schema`. A field that neither the core nor the plugin knows is
   still an error, as today.

Sections of installed but unselected standards are validated too, so a
typo does not wait until the standard is switched.

## Value types (`sintonia/standards/base.py`)

```python
API = 1


@dataclass(frozen=True)
class Multiplex:
    """
    What a tuner tunes to: an RF channel or transponder carrying several
    services. Viewers of equal multiplexes share a tuner, so a standard
    subclasses it with whatever tells two of its multiplexes apart
    (bandwidth, PLP, polarization).

    :param int frequency: Centre frequency in Hz.
    :param str label: How people name it, such as ``'UHF 22'``. Not
     compared.
    """

    frequency: int
    label: str = field(default='', compare=False)


@dataclass
class Service:
    """
    A service found by a scan or an import, before numbering.

    :param Multiplex multiplex: Where it is broadcast.
    :param int service_id: MPEG-TS program number.
    :param str name: Name as broadcast.
    :param tuple number: Suggested channel number, ``(6, 1)`` or
     ``(101,)``; ``None`` to number it after the others.
    :param identity: Equal for the same service received on two
     multiplexes (a repeater): only the cleaner reception is kept.
     ``None`` never matches.
    :param float quality: Higher is better. The core sets it to minus the
     share of corrupt packets of the reception.
    """

    multiplex: Multiplex
    service_id: int
    name: str
    number: tuple | None = None
    identity: object = None
    quality: float = 0.0


@dataclass
class Reception:
    """
    One probed multiplex: what the core measured, and the tables the
    standard collected.
    """

    multiplex: Multiplex
    locked: bool = False
    signal_dbm: float | None = None
    cnr_db: float | None = None
    errors: float | None = None   # share of corrupt packets once settled
    tables: 'Tables | None' = None


class Tables:
    """
    Collects one multiplex's service information from its stream.
    """

    def feed(self, data):
        """
        :param bytes data: Transport stream bytes, whole packets or not.

        :return: Whether every table was seen (``complete``).
        """
        raise NotImplementedError

    @property
    def complete(self):
        """
        Whether every table was seen, so the scan can stop early.
        """
        raise NotImplementedError

    def names(self):
        """
        Names of every service seen, TV or not, for the scan progress.
        """
        raise NotImplementedError
```

## The plugin surface

```python
class Standard:
    """
    A family of digital TV broadcasting: what Sintonía needs to tune to
    it, scan it, and number its channels. Subclass it and register the
    subclass in the ``sintonia.standards`` entry point group, under its
    ``name``.

    One instance is created per configuration or scan.

    :param options: ``[standards.<name>]``, validated against ``schema``
     and with defaults filled.
    :type options: objns.Namespace
    """

    #: Name in the configuration and the entry point: lowercase letters
    #: and digits (``'isdbt'``, ``'dvbt2'``, ``'atsc'``).
    name = None

    #: Name for people: ``'ISDB-T'``.
    title = None

    #: Plugin API version implemented; the core refuses other versions.
    api = API

    #: ``SYS_*`` delivery systems; a tuner supporting any can be used.
    delivery_systems = frozenset()

    #: ferberus schema of ``[standards.<name>]``.
    schema = {}

    #: ferberus schema of the fields this standard adds to
    #: ``[[channels]]``.
    channel_schema = {}

    #: ``sintonia scan`` channels when ``--channels`` is not given.
    default_plan = None

    def __init__(self, options):
        self.options = options

    # Tuning

    def multiplex(self, channel):
        """
        :param channel: A ``[[channels]]`` entry, validated.
        :type channel: objns.Namespace

        :return: The multiplex carrying it.
        :rtype: Multiplex
        """
        raise NotImplementedError

    def channel_fields(self, multiplex):
        """
        The reverse of ``multiplex()``, for writing scan results.

        :param Multiplex multiplex: A multiplex of this standard.

        :return: ``frequency`` and this standard's channel fields, leaving
         out the ones at their defaults.
        :rtype: dict
        """
        raise NotImplementedError

    def properties(self, multiplex):
        """
        :param Multiplex multiplex: What to tune to.

        :return: ``(DTV_*, value)`` pairs for ``FE_SET_PROPERTY``, without
         ``DTV_CLEAR`` and ``DTV_TUNE``, which the core adds.
        :rtype: list
        """
        raise NotImplementedError

    def tune(self, frontend, multiplex):
        """
        Start tuning; return at once, the core waits for the lock.
        Override when tuning needs more than properties, such as DiSEqC
        commands for a satellite dish.

        :param frontend.Frontend frontend: An open frontend.
        :param Multiplex multiplex: What to tune to.

        :raises OSError: If the driver rejects the parameters.
        """
        frontend.set_properties(self.properties(multiplex))

    # Scanning

    def plan(self, spec):
        """
        :param str spec: What to scan, in this standard's terms, such as
         RF channels ``'7-13,14-51'``.

        :return: The multiplexes to probe, in order.
        :rtype: list

        :raises ValueError: If ``spec`` is invalid.
        """
        raise NotImplementedError

    def tables(self):
        """
        :return: A new collector for one multiplex.
        :rtype: Tables
        """
        raise NotImplementedError

    def services(self, receptions):
        """
        The services worth watching. All receptions come at once, since a
        standard may number one multiplex from another's tables, as
        ISDB-T does when a NIT was lost.

        :param list receptions: Every ``Reception`` of the scan.

        :return: The TV services, with suggested numbers.
        :rtype: list
        """
        raise NotImplementedError

    def number(self, services):
        """
        Give every service a unique number.

        The default keeps the cleaner of repeated services, then resolves
        collisions: a service whose name carries a free number of the same
        major takes it (BETHEL 50.31), others take the next free minor
        (or number), and unnumbered services go last. This is what
        ``scanner.to_channels()`` does today.

        :param list services: ``Service`` objects, each with ``quality``
         set by the core.

        :return: ``(service, number)`` pairs in Up/Down order.
        :rtype: list
        """
        ...

    # Import

    def from_dvbv5(self, entries):
        """
        Services from a ``dvbv5-scan`` channel file.

        :param list entries: Parsed entries (``name`` and the file's keys)
         whose ``DELIVERY_SYSTEM`` is one of ``delivery_systems``.

        :return: ``Service`` objects.
        :rtype: list

        :raises NotImplementedError: If this standard cannot import; the
         core says so.
        """
        raise NotImplementedError

    # Checks

    #: Oldest ffmpeg that decodes this standard, and why.
    min_ffmpeg = None
    min_ffmpeg_reason = None

    def check(self, config):
        """
        Extra start-up checks.

        :raises sintonia.checks.CheckError: Saying what is wrong and how
         to fix it.
        """
```

## The shared DVB layer (`sintonia/standards/dvb.py`)

`DvbFamily(Standard)` implements what DVB and ISDB-T share:

- **Table collection**: today's `si.Multiplex`, renamed `DvbTables` so it
  does not clash with the new `Multiplex`. PAT, SDT and NIT.
- **`services()`**: reads the SDT and filters with `is_tv()`.
- **`from_dvbv5()`**: converting dvbv5 files.

It leaves subclasses three hooks:

- `service_number(tables, service_id)`: the numbering rule; `None` falls
  back to a number in the name, then to the RF channel.
- `is_tv(service_id, service)`: which services are TV.
- `charset`: the default character set for text without a selector.

## ISDB-T (`sintonia/standards/isdbt.py`)

```python
@dataclass(frozen=True)
class IsdbtMultiplex(Multiplex):
    bandwidth: int = 6000000


class Isdbt(DvbFamily):

    name = 'isdbt'
    title = 'ISDB-T'
    delivery_systems = frozenset({SYS_ISDBT})
    schema = {
        'region': {'type': 'string', 'default': 'americas',
                   'allowed': list(BAND_PLANS)},
        'oneseg': {'type': 'boolean', 'default': False},
    }
    channel_schema = {
        'bandwidth': {'type': 'integer', 'default': 6000000, 'min': 1},
    }
    default_plan = '7-69'
    charset = 'iso8859-15'          # ABNT NBR 15603

    def multiplex(self, channel):
        return IsdbtMultiplex(
            channel.frequency, self._label(channel.frequency),
            channel.bandwidth,
        )

    def properties(self, multiplex):
        return [(DTV_DELIVERY_SYSTEM, SYS_ISDBT),
                (DTV_FREQUENCY, multiplex.frequency),
                (DTV_BANDWIDTH_HZ, multiplex.bandwidth)]

    def service_number(self, tables, service_id):
        # Remote control key, and the service number plus one.
        if tables.remote_key is None:
            return None
        return (tables.remote_key, (service_id & 0x7) + 1)

    def is_tv(self, service_id, service):
        ...     # TV service types; one-seg only if options.oneseg

    min_ffmpeg = (8, 1)     # for the LATM audio
    min_ffmpeg_reason = 'to decode ISDB-Tb audio'
```

`region = 'americas'` is the 6 MHz plan of today (VHF 7–13, UHF 14–69);
`BAND_PLANS` leaves room for others without a new plugin.

## Discovery (`sintonia/standards/__init__.py`)

- **`available()`** reads the `sintonia.standards` entry points. A plugin
  whose `api` or `name` does not match its entry point is skipped with a
  warning.
- **`load(config)`** returns an instance of the selected standard.

Sintonía registers its own plugin the same way, so the core never names
one:

```toml
[project.entry-points."sintonia.standards"]
isdbt = "sintonia.standards.isdbt:Isdbt"
```

The plugin API is documented as **provisional** while `API = 1`: it may
change in a minor release until a second standard has been built on it.

## Core changes

- **`frontend.py`** (today's `dvb.py`):
  - New `set_properties()`, and `delivery_systems()` from the kernel's
    list of supported systems (`DTV_ENUM_DELSYS`).
  - The `DTV_*` and `SYS_*` constants become part of the API.
- **`streams.Tuner`**:
  - Holds a `Multiplex` instead of a frequency, and tunes through
    `standard.tune()`.
  - `choose_tuner()` and pre-warming compare multiplexes instead of
    frequencies.
  - The state API still reports `frequency`, and adds the multiplex
    label.
- **`scanner.py`** keeps only what is generic:
  - The tuner threads, waiting for the lock, settle-then-measure (it
    counts corrupt packets itself).
  - `describe()`.
  - TOML output names the standard (`standard = ...`) unless it is the
    default.
- **`psi.py`** gets the generic part of `si.py`: the section reader, CRC,
  PAT and text decoding.
- **CLI**:
  - `scan` and `import` gain `--standard NAME` (default `isdbt`) and a
    repeatable `--set KEY=VALUE`, validated against the standard's
    schema. Plugins never touch argparse.
  - `--oneseg` stays as an alias for `--set oneseg=true`, so 1.x does not
    break.
  - New `sintonia standards`: lists the installed standards, their API
    version and options.
- **`checks`**:
  - Every tuner must support one of the standard's delivery systems.
  - The standard's own checks are added to the core's.

## Decisions

1. **Channel numbers are tuples of integers**: `(6, 1)` for ISDB-T and
   ATSC, `(101,)` for DVB's single numbers. Collision handling stays
   generic in `number()`. The string form in the config does not change.
2. **`--set KEY=VALUE` for scan options**, instead of plugins adding their
   own flags. Less polished, but plugins stay unaware of the command line,
   and options mean the same in TOML and on the command line.
3. **`services()` receives all receptions at once**, not one multiplex at
   a time. ISDB-T needs it for its fallback when the NIT is lost, and it
   costs other standards nothing.

## Implementation steps

Each step keeps the suite green and ISDB-T behaviour unchanged.

1. **Frontend**: rename `dvb.py` to `frontend.py`; add `set_properties()`
   and `delivery_systems()`; `tune()` becomes a thin wrapper, removed at
   the end.
2. **Base module**: `standards/base.py` (types, `Standard`, `API`) and the
   registry with entry points.
3. **Split `si.py`**: generic parts to `psi.py`; DVB tables to
   `standards/dvb.py`.
4. **ISDB-T plugin**: move the band plan, numbering, one-seg filter and
   dvbv5 conversion from `scanner.py` and `scan.py` into
   `standards/isdbt.py`; the generic numbering into `Standard.number()`.
5. **Configuration**: `standard` and `standards`, the two-pass
   validation, channel schemas.
6. **Streams**: multiplex keys in `Tuner`, `choose_tuner()`, pre-warming.
7. **CLI and checks**: `--standard`, `--set`, `sintonia standards`,
   delivery system check.
8. **Docs**: README (supported standards, the plugin API, how to write a
   plugin), `docs/plan.md`, an example plugin in the tests.

## Testing

- The existing suite and recorded samples must pass unchanged, with the
  same scan output for the Costa Rica captures.
- A **fake standard** in the tests, registered through an entry point of
  a test distribution (or by monkeypatching the registry), exercises the
  core with a standard that is not DVB: its own multiplex type, numbers
  of one integer, a config section.
- Config tests: 1.0 files still valid; unknown standard, unknown option,
  option of the wrong type, channel field from another standard.
- Registry tests: mismatched `name` or `api` skipped with a warning.

## Compatibility

- No `standard` means `'isdbt'`; no `[standards.isdbt]` means its
  defaults. `bandwidth` on channels stays valid.
- The HTTP API and UI do not change; the state gains a multiplex label.
- `sintonia scan` and `import` output now starts with the command that
  made it and `standard = '<name>'`, for every standard. 1.0 would reject
  the `standard` line; the configuration is not settled yet, so
  consistency wins.

## Later

- A per-channel `standard` override, for a host receiving two standards
  (border areas, or DVB-T plus DVB-C). The multiplex keys already keep
  them apart; tuner choice would also match delivery systems.
- DVB-T/T2 plugin, then ATSC, each "supported but untested" until a user
  with the broadcast confirms it and, ideally, contributes a capture.

## Implementation notes

Where the implementation differs from the design above, and why:

- **Checks**: `Standard.check()` raises `CheckError`, like the core's
  checks, instead of returning problems. The ffmpeg version is declared
  (`min_ffmpeg`, `min_ffmpeg_reason`) rather than checked by the plugin:
  the core already runs `ffmpeg -version`. The core's own minimum is now
  8.0; ISDB-T raises it to 8.1.
- **`Tables`** has no `pids` (it gets the whole stream and filters itself,
  as the section reader did) and no `has_services`; `names()` serves the
  scan progress. The core measures corrupt packets itself.
- **Scan output** always writes `standard = '<name>'`, followed by a
  comment to add settings below it: TOML puts a key that follows a
  `[table]` in that table. The configuration check recognises that
  mistake and says so. The options are not written as settings (they
  shape the scan, not the channels); the header records the command
  instead, with the options not at their defaults:
  `sintonia scan --standard isdbt --set oneseg=true --channels 15,22`.
- **`Service.quality`** is a float, higher is better.
- **`DvbFamily`** hooks: `service_number()`, `is_tv(service_id, service)`,
  `charset`, `fallback_major(multiplex)` (ISDB-T: the RF channel) and
  `dvbv5_multiplex(entry)`. `decode_text()` takes the default character
  set (EN 300 468: ISO 6937, approximated by ISO 8859-1; ISDB-T: ISO
  8859-15).
- **Import numbering**: numbers are tuples, so a service named
  `38.02 OPA` is imported as `38.2`, as the scan and TVs number it, not
  `38.02`. Apart from the header and the `standard` line, the output is
  byte-for-byte the same, checked against the 1.0 output for the
  recorded captures and the dvbv5 sample.
- **Frontend**: `Frontend.open(readonly=True)` reads the delivery systems
  while the server is tuning, so `sintonia check` works next to it. An
  adapter whose capabilities cannot be read passes the check.

Verified on the TBS6814: all four adapters report ISDB-T; a scan of UHF
15, 22, 29, 40 and 50 reads the same signal, C/N and error shares as 1.0;
the server, built as an image, played 3.1 in a browser over HTTPS and
changed channel with pre-warming across multiplexes.
