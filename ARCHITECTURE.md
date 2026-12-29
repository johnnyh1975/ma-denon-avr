# Architecture

How the Denon & Marantz AVR provider is built, and the boundaries a change has to keep. For people and coding agents who work on the code.

| Question | Page |
|---|---|
| How do I contribute? | [CONTRIBUTING.md](CONTRIBUTING.md) |
| Which rules does a change follow? | [AGENTS.md](AGENTS.md) |
| How is it built, and why? | this page |
| How exactly do zones, groups, takeovers and announcements behave? | [the provider's README](denon_avr/README.md) |

## The picture

The provider controls the receiver. The music does not pass through it.

```mermaid
flowchart TB
    subgraph MA["Music Assistant server"]
        direction LR
        CTRL["Players controller<br/>puts control and audio on one player"]
        AUDIO["AirPlay, DLNA and Sendspin<br/>providers"]
        STREAM["Stream server"]
        CTRL --- AUDIO
        CTRL --- STREAM
    end

    subgraph PROV["This provider: denon_avr/"]
        direction LR
        PROVIDER["DenonAvrProvider<br/>provider.py<br/>finds receivers"]
        PLAYER["DenonZonePlayer<br/>player.py<br/>one per zone"]
        RECEIVER["DenonReceiver<br/>receiver.py<br/>one per receiver"]
        RENDERER["ReceiverRenderer<br/>renderer.py<br/>one per receiver"]
        PROVIDER --> PLAYER
        PLAYER --> RECEIVER
        PLAYER --> RENDERER
    end

    LIB["denonavr library<br/>_vendor/denonavr"]
    AVR(["Denon or Marantz receiver"])

    CTRL <--> PLAYER
    RECEIVER -->|"reads"| LIB
    PLAYER -->|"commands"| LIB
    LIB <-->|"control: HTTP, telnet if switched on"| AVR
    RENDERER -->|"Zone 2 and 3: play this address (UPnP)"| AVR
    AUDIO ==>|"music of the receiver's player"| AVR
    STREAM ==>|"music Zone 2 or 3 plays by itself"| AVR
```

Thin lines are control, thick lines are music.

| Part | Is responsible for | Leaves to others |
|---|---|---|
| `provider.py` | finding receivers, connecting them once, registering a player per zone, ids | what a zone does |
| `player.py` | one zone in Music Assistant: power, volume, input, options, grouping, who has the stream. It sends its commands to the library itself | when and how the state is read |
| `receiver.py` | the connection to one receiver: polling, telnet, which zones exist, the volume scale | Music Assistant's players and groups |
| `renderer.py` | finding the receiver's media renderer, for Zone 2 and Zone 3 | when a zone may play |
| `_vendor/denonavr/` | the receiver's protocol | everything else. It is a copy: see [its README](denon_avr/_vendor/README.md) |

## The way of a value

```mermaid
sequenceDiagram
    participant A as Receiver
    participant L as denonavr
    participant R as DenonReceiver
    participant P as DenonZonePlayer
    participant M as Music Assistant

    Note over A,M: The state is read
    R->>L: read every zone (poll)
    L->>A: HTTP
    A-->>L: XML
    L-->>R: decoded values
    R->>P: something changed
    P->>L: reads the zone's values
    P->>M: reports the player's state

    Note over A,M: The user changes the volume
    M->>P: volume_set(60)
    P->>L: the level in dB
    L->>A: command
    P->>R: read the zones back (without telnet)
```

- **One read covers all zones.** The receiver's player polls for them.
- **Telnet is opt-in.** With it, the receiver pushes changes. The poll goes on, less often.
- **The library holds the state.** `_read_state` in `player.py` is where it becomes Music Assistant's.

**None means that the receiver has not reported it.** It is not zero, and not off.

## Decisions, and why

| Decision | Why |
|---|---|
| **HTTP first, telnet only on request** | Most receivers take one telnet client, and Home Assistant often holds it |
| **The main zone is a control protocol**, Zone 2 and Zone 3 are native players | AirPlay and DLNA bring the audio of the receiver's player. The other zones have no audio protocol, and would count as unreachable |
| **The last start wins the stream** | A receiver has one network stream, shared by AirPlay, DLNA, HEOS, and all zones |
| **By itself, the provider switches a zone off only while it still plays from the network** | Music must never end a film |
| **The library ships with the provider**, with two small changes | The released version cannot be installed on Python 3.14. The folder goes once a release has both |
| **The behaviour is modelled on what is there**: Yamaha MusicCast for options, Denon AVR Plus for "Music plays in" | Users find the same thing in the same place |

The details of each are in [the provider's README](denon_avr/README.md).

## Where does my change go?

| I want to add | Start at |
|---|---|
| an option of the receiver | `_build_options` and `set_option` in `player.py`, a key in `constants.py`, then the texts |
| a network input a receiver names differently | the input lists in `constants.py` |
| a different way of asking older receivers | `receiver.py` |
| a fix in the library | [denonavr](https://github.com/ol-iver/denonavr) first; here only as described in [its README](denon_avr/_vendor/README.md) |

## Size

`player.py` is the large module. A new topic gets a module of its own, as the media renderer did, instead of making it longer.
