# Judge calibration

```
Judge: claude-opus-5-5 (effort low), rubric c368bdc0a045
Sample: 15 drafts labelled by hand (10 good, 5 bad)
Agreement: 15 of 15
TPR: 1.00   (judge good, of the drafts labelled good; target >= 0.80)
TNR: 1.00   (judge bad, of the drafts labelled bad)

                  judge good   judge bad   no grade
human good             10           0          0
human bad               0           5          0

TPR meets the target. The judge is still not used alone: code checks always run first.

Judge cost: $0.2260
```
