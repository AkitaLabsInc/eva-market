# JSON Canvas — worked examples

Each example below is a complete, valid canvas document. Ids are 16 hex
characters; the layout in every case keeps boxes clear of each other and
groups behind their children in array order.

## A concept map around one question

```json
{
  "nodes": [
    {
      "id": "a91f3d2c5e708b14",
      "type": "text",
      "x": 240,
      "y": 180,
      "width": 360,
      "height": 150,
      "text": "# Why did bench three wilt?\n\nThree candidate causes, one per branch.",
      "color": "3"
    },
    {
      "id": "b207c94d61f5a830",
      "type": "text",
      "x": 0,
      "y": 0,
      "width": 300,
      "height": 140,
      "text": "## Water pressure\n\nNorth line fell at noon."
    },
    {
      "id": "c55e01f9d3a7462b",
      "type": "text",
      "x": 700,
      "y": 0,
      "width": 300,
      "height": 140,
      "text": "## Feed mix\n\nSecond bed may differ."
    },
    {
      "id": "d84072be195cf367",
      "type": "text",
      "x": 320,
      "y": 440,
      "width": 300,
      "height": 140,
      "text": "## Heat spike\n\nVent was shut all afternoon.",
      "color": "1"
    }
  ],
  "edges": [
    {
      "id": "e19a6c04b72d5f81",
      "fromNode": "a91f3d2c5e708b14",
      "fromSide": "top",
      "toNode": "b207c94d61f5a830",
      "toSide": "bottom",
      "label": "check first"
    },
    {
      "id": "f66309d58ac41e27",
      "fromNode": "a91f3d2c5e708b14",
      "fromSide": "right",
      "toNode": "c55e01f9d3a7462b",
      "toSide": "left"
    },
    {
      "id": "07d2b48e91c6f305",
      "fromNode": "a91f3d2c5e708b14",
      "fromSide": "bottom",
      "toNode": "d84072be195cf367",
      "toSide": "top",
      "color": "1"
    }
  ]
}
```

## A three-column board

Groups come first in the array so their cards render on top of them.
Each card sits inside its column's bounds with padding to spare.

```json
{
  "nodes": [
    {
      "id": "1a2b3c4d5e6f7081",
      "type": "group",
      "x": 0,
      "y": 0,
      "width": 320,
      "height": 520,
      "label": "Queued",
      "color": "3"
    },
    {
      "id": "2b3c4d5e6f708192",
      "type": "group",
      "x": 360,
      "y": 0,
      "width": 320,
      "height": 520,
      "label": "Making",
      "color": "5"
    },
    {
      "id": "3c4d5e6f708192a3",
      "type": "group",
      "x": 720,
      "y": 0,
      "width": 320,
      "height": 520,
      "label": "Shipped",
      "color": "4"
    },
    {
      "id": "4d5e6f708192a3b4",
      "type": "text",
      "x": 24,
      "y": 56,
      "width": 272,
      "height": 96,
      "text": "## Kiln firing\n\nBook the big kiln for Friday."
    },
    {
      "id": "5e6f708192a3b4c5",
      "type": "text",
      "x": 384,
      "y": 56,
      "width": 272,
      "height": 96,
      "text": "## Glaze test\n\nAwaiting the cobalt sample.",
      "color": "2"
    },
    {
      "id": "6f708192a3b4c5d6",
      "type": "text",
      "x": 744,
      "y": 56,
      "width": 272,
      "height": 96,
      "text": "## Market stall\n\n~~Reserve the corner pitch~~"
    }
  ],
  "edges": []
}
```

## Sources feeding a claim

File and link nodes carry the evidence; edges say what each source does
for the argument.

```json
{
  "nodes": [
    {
      "id": "71a9c3d50e2f846b",
      "type": "text",
      "x": 320,
      "y": 200,
      "width": 420,
      "height": 190,
      "text": "# Claim\n\nThe north beds outperformed the south beds this season.",
      "color": "5"
    },
    {
      "id": "83bd50e71a9c3d5a",
      "type": "file",
      "x": 0,
      "y": 20,
      "width": 260,
      "height": 160,
      "file": "Fieldwork/Yield Sheet 2027.md"
    },
    {
      "id": "94ce61f82b0d4e6c",
      "type": "file",
      "x": 0,
      "y": 240,
      "width": 260,
      "height": 160,
      "file": "Fieldwork/Soil Survey.md",
      "subpath": "#Phosphorus"
    },
    {
      "id": "00000000c0ffee00",
      "type": "link",
      "x": 0,
      "y": 460,
      "width": 260,
      "height": 110,
      "url": "https://example.invalid/weather-archive"
    },
    {
      "id": "00000000c1002133",
      "type": "file",
      "x": 800,
      "y": 170,
      "width": 280,
      "height": 210,
      "file": "Attachments/bed-layout.png"
    }
  ],
  "edges": [
    {
      "id": "00000000c1004355",
      "fromNode": "83bd50e71a9c3d5a",
      "fromSide": "right",
      "toNode": "71a9c3d50e2f846b",
      "toSide": "left",
      "label": "measured by"
    },
    {
      "id": "00000000c1006577",
      "fromNode": "94ce61f82b0d4e6c",
      "fromSide": "right",
      "toNode": "71a9c3d50e2f846b",
      "toSide": "left",
      "label": "enabled by"
    },
    {
      "id": "00000000c1008799",
      "fromNode": "00000000c0ffee00",
      "fromSide": "right",
      "toNode": "71a9c3d50e2f846b",
      "toSide": "left",
      "label": "rules out weather"
    },
    {
      "id": "00000000c100a9bb",
      "fromNode": "71a9c3d50e2f846b",
      "fromSide": "right",
      "toNode": "00000000c1002133",
      "toSide": "left",
      "label": "shown in"
    }
  ]
}
```

## A small decision flowchart

The loop-back edge is what turns the retry branch into a loop: it leaves
the decision's side, carries no arrowhead at its tail (`fromEnd: none`),
and lands on the gather step.

```json
{
  "nodes": [
    {
      "id": "00000000c100cbdd",
      "type": "text",
      "x": 220,
      "y": 0,
      "width": 260,
      "height": 70,
      "text": "**Submit expense report**",
      "color": "4"
    },
    {
      "id": "00000000c100edff",
      "type": "text",
      "x": 220,
      "y": 120,
      "width": 260,
      "height": 80,
      "text": "Gather receipts\nand total them"
    },
    {
      "id": "00000000c100ff10",
      "type": "text",
      "x": 220,
      "y": 250,
      "width": 260,
      "height": 100,
      "text": "**Decision**\n\nTotal under the limit?",
      "color": "3"
    },
    {
      "id": "00000000c1011021",
      "type": "text",
      "x": 560,
      "y": 260,
      "width": 240,
      "height": 80,
      "text": "File it in the portal"
    },
    {
      "id": "00000000c0ffff11",
      "type": "text",
      "x": 0,
      "y": 260,
      "width": 240,
      "height": 80,
      "text": "Request a higher limit",
      "color": "1"
    },
    {
      "id": "00000000c1001022",
      "type": "text",
      "x": 300,
      "y": 430,
      "width": 240,
      "height": 70,
      "text": "**Done**",
      "color": "4"
    }
  ],
  "edges": [
    {
      "id": "00000000c1003244",
      "fromNode": "00000000c100cbdd",
      "fromSide": "bottom",
      "toNode": "00000000c100edff",
      "toSide": "top"
    },
    {
      "id": "00000000c1005466",
      "fromNode": "00000000c100edff",
      "fromSide": "bottom",
      "toNode": "00000000c100ff10",
      "toSide": "top"
    },
    {
      "id": "00000000c1007688",
      "fromNode": "00000000c100ff10",
      "fromSide": "right",
      "toNode": "00000000c1011021",
      "toSide": "left",
      "label": "Yes",
      "color": "4"
    },
    {
      "id": "00000000c10098aa",
      "fromNode": "00000000c100ff10",
      "fromSide": "left",
      "toNode": "00000000c0ffff11",
      "toSide": "right",
      "label": "No",
      "color": "1"
    },
    {
      "id": "00000000c100bacc",
      "fromNode": "00000000c0ffff11",
      "fromSide": "top",
      "fromEnd": "none",
      "toNode": "00000000c100edff",
      "toSide": "left",
      "toEnd": "arrow"
    },
    {
      "id": "00000000c100dcee",
      "fromNode": "00000000c1011021",
      "fromSide": "bottom",
      "toNode": "00000000c1001022",
      "toSide": "top"
    }
  ]
}
```
