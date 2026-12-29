# DW Hip File Size

Shows which nodes take up the space in a Houdini scene file, the way the
Performance Monitor shows which nodes take up the cook time.

It reads the saved `.hip`, `.hiplc` or `.hipnc` file and adds up the bytes each
node stores in it. Nothing is cooked and nothing is estimated: the totals add up
to the size of the file. A 20 MB scene with 28,000 nodes takes about a quarter
of a second.

- **Networks**: every network and node, largest first, sizes added up through
  each network.
- **Largest nodes**: every node by its own size, with a filter.
- **Kinds of data**: the file split by what is stored (parameter values, spare
  parameter interfaces, locked geometry, keyframes...).
- Heavy nodes say why, for example "locked node: its geometry is stored in the
  file". Double-click a row to go to the node.
- By default it reads the file as last saved. **Include unsaved changes**
  measures a temporary copy of the scene instead; the scene is not saved or
  renamed.

## Install

1. Download this repository (Code > Download ZIP) and unzip it.
2. Copy **both** `DW_HipSize.json` and the `DW_HipSize` folder from
   `misc_Houdini/hip_file_size` into your Houdini `packages` folder, for example
   `Documents/houdini21.0/packages`. Make the folder if it isn't there.
3. Start Houdini.

To remove it, delete those two again.

## Use

- Add the **DW Hip Size** shelf to a shelf set (the + at the end of the shelf
  tabs > Shelves), and click **Hip File Size**.
- Or add a pane tab: New Pane Tab Type > **DW Hip File Size**.
- Or from Python: `import DW_HipSizeWindow; DW_HipSizeWindow.show()`

## Without Houdini

`DW_HipSize.py` needs only Python 3, so scenes can be checked in batch:

    python DW_HipSize.py shot_v012.hiplc              the 20 largest nodes
    python DW_HipSize.py --top 50 scenes/*.hip        more rows, many files
    python DW_HipSize.py --json "D:/jobs/**/*.hip*"   everything, as JSON

From a script:

    import DW_HipSize
    report = DW_HipSize.read("shot_v012.hiplc")
    for row in report.largest(20, nodes_only=True):
        print(row.own, row.path, row.note())

## What it needs

- The window: Houdini 21 or newer (it uses PySide6). Tested in 21.0.792 and
  22.0.508 on Windows.
- The reader and the command line: any Python 3. They also run inside Houdini
  19.5 and 20.5.

## Limits

- Limited-commercial and non-commercial files hide the length of each section.
  The reader works it out another way, explained at the top of `DW_HipSize.py`.
  Run against full-commercial files, where the lengths are stored, that way
  finds exactly the same sections. One case could still fool it: a node whose
  data holds a whole scene archive under this scene's own node paths. The total
  stays right, bytes may shift between neighbouring nodes, and the window says
  so when it sees one.
- The numbers that unlock scene-wide sections in limited-commercial files were
  worked out from the scenes on one machine. If a newer Houdini changes them,
  the reader falls back to the rules it uses for nodes.
- An asset saved inside the scene is counted as one scene-wide entry, not
  per node.
