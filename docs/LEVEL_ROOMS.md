# Level rooms: an open sealed file out of the user's own reach (design, roadmap #31)

Status: step 1 built (5 December 2026): zenos-roomd, the room accounts, and every sealed file of L3 and above
(text, pictures, video, PDF, office files) opening in a room. Steps 3 and 4 below are not built yet. This replaces SELinux MLS as the first way to do roadmap item #31
("no program can write a copy of an open sealed file to a lower level"); the reasons are below.

## The gap today

When a sealed file is opened, `zenos.py` decrypts it in the person's own account and writes the plaintext to
`/dev/shm/zenos-<uid>/` (mode 0700) while the viewer or office engine shows it (`cmd_open`, `media_view`,
`office_edit`). The folder keeps out other accounts, but not other programs of the same person: any program the
person runs can read that file and write a copy into an L1 folder, a USB stick or a network share. The viewers are
told the level (`ZENOS_SEALED_LEVEL`) and refuse to save lower, but that is the viewers' own good behaviour, not a
rule the system enforces. zenos-guardd notices copies to USB sticks and bulk reads, not a copy of the content written
under another name into a lower folder.

`kernel.yama.ptrace_scope = 1` already keeps other programs of the person from attaching to a viewer or reading its
memory. It does not keep them from reading the plaintext file, or the viewer's files through `/proc/<pid>/root`.

## The rule

The plaintext of a file of level N exists only in a place that no program of the person's own account can read, and
the programs that can read it can write only to places of level N or higher.

## How: each level has its own account

- Five system accounts, `zenos-room1` … `zenos-room5`, with no login, no home folder and no shell.
- A root service, zenos-roomd, opens a sealed file of level N on request from the person's session: it checks the
  same things `zenos.py open` checks today (signature, session level or grant, halted PC, the key service), gets the
  plaintext from the key service itself, and puts it in a tmpfs that only `zenos-roomN` can read
  (`/run/zenos/rooms/<id>`, 0700). The plaintext never passes through the person's account.
- roomd starts the viewer (text view, pictures, video, PDF, the office window) as `zenos-roomN`, in the existing
  sandbox (`zsandbox.py`: bubblewrap, every namespace unshared but the display, seccomp, no network at L4 and up),
  with the room's tmpfs as its only writable place apart from the level folders below.
- Writing down is refused by the kernel, not by the viewer: `zenos-roomN` can write only into its own tmpfs. It has
  no right to write into the person's home or Desktop, `/tmp`, `/dev/shm`, USB sticks or any other place.
- Saving: the viewer saves into the room's tmpfs. When the window closes (and when the person saves a copy), roomd
  seals the content at level N and writes the sealed file into the place asked for, which must be a level folder of
  level N or higher. A plaintext copy never leaves the room.
- Other programs of the person cannot read the room's files or its memory: they run under another account, and
  `/proc/<pid>/root` and `/proc/<pid>/mem` of another account's process are refused to them.

## What a room still shares with the person's desktop

- The screen. ZENOS's desktop session is X11 (`plasmax11`); an X11 client can read other windows' pixels. The room
  connects to the person's display through a cookie roomd grants to `zenos-roomN` for the room's lifetime only. What
  is on the screen can be photographed or captured; that was already true, and the level watermark stays.
- The clipboard. The room's viewers keep today's rules (no selection, copy or drag in the text view at L3 and up;
  the flow decision for the clipboard). Under X11 the clipboard is the display server's, so these stay the viewers'
  rules, not the kernel's. Moving to Wayland, where the compositor decides, is a later step.
- Input. Under X11 another client can send keystrokes to the room's window. The room's apps do not accept commands
  that write outside the room (they already refuse a lower save target).

## Why not SELinux MLS first

The ZENOS kernel (Debian 6.12) has SELinux built in but not active: its active security modules are Landlock,
Yama, AppArmor and the others in `CONFIG_LSM`, and AppArmor is the default. Turning on SELinux with the MLS policy
means relabelling the whole system and running KDE Plasma under a policy it is not packaged for, with a high chance
of a desktop that breaks on updates. AppArmor cannot close the gap on its own: an unconfined program of the person
can read a confined program's files through `/proc` without any check by the confined program's profile. Separate
accounts close the gap with the oldest and best-tested rule Linux has (ownership and permissions) and change nothing
for the rest of the desktop. SELinux MLS stays on the roadmap as the step after this.

## Steps

1. zenos-roomd and the room accounts; the text viewer and media viewers in rooms. Tests: a program of the person
   cannot read the plaintext or reach it through `/proc`, and the room cannot write anywhere outside its tmpfs.
2. The office window in a room, with saving and sealing by roomd.
3. The proof: the room decision (who may open, where roomd may put a sealed copy) in `formal/ZenosFormal`.
4. Wayland session, so the clipboard and input rules move from the viewers into the compositor.
