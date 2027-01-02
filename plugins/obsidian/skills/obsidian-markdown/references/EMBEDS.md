# Embeds — pulling vault content into a note

An embed reuses the wikilink target syntax with a `!` in front. The content
stays in its original file; the embedding note shows a live rendering.

## Notes and parts of notes

```markdown
![[Field Journal]]                  the whole note
![[Field Journal#Harvest]]          one heading's section
![[Field Journal#^bench-one]]       one block identifier
![[Harvest Log#^watering-list]]     a whole list, via its block id
```

For the block form, the list in the source note carries the identifier on
the line after it:

```markdown
- bench one — watered
- bench two — watered

^watering-list
```

## Images

```markdown
![[greenhouse-bench-three.jpg]]          natural size
![[greenhouse-bench-three.jpg|640]]      width 640, height follows
![[greenhouse-bench-three.jpg|640x480]]  width and height
```

Images that live outside the vault use ordinary Markdown image syntax, and
the same size suffix works after the alt text:

```markdown
![Bench three|320](https://example.invalid/bench.jpg)
```

## Audio and video

```markdown
![[pump-recording.mp3]]
![[timelapse.ogg]]
```

Obsidian renders a player for the formats it can decode; no sizing syntax
is needed.

## Documents

```markdown
![[soil-survey.pdf]]              first page
![[soil-survey.pdf#page=4]]       a chosen page
![[soil-survey.pdf#height=500]]   taller viewport
```

## A saved view from Bases

```markdown
![[Field Experiments.base]]                  every view, in file order
![[Field Experiments.base#By bench]]         the named view only
```

## Search results, live

A `query` fence embeds the results of a search instead of a single file:

````markdown
```query
tag:#fieldwork status:ongoing
```
````

The block re-runs as the vault changes, which makes it handy for standing
dashboards inside a project note.
