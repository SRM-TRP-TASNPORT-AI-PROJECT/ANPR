# Making accuracy better over time

The loop is: **gate reads → you confirm or fix → export → retrain on Colab → install**.

1. Run the gate for a week. Keep *Settings > Storage > Save full camera frames* on "Only for reads that need a look".
2. Clear the **Review** queue daily (keyboard only: type the fix, Enter). Every verified read becomes a labelled example; "Not a plate" reads become negatives.
3. **Review > Export training data** gives a zip with `ocr/` crops + `labels.csv`, and `detector/` images + YOLO labels + `data.yaml`.
4. Optional: upload `detector/` to Roboflow (free tier) for augmentation and extra labelling.
5. Open `notebooks/retrain_colab.ipynb` in Google Colab (free T4), run all cells, download `plate_detector.onnx`.
6. **Settings > Detector model > Install model**. Roll back by copying the `.bak` next to it.

Measure honestly with `python tools/benchmark.py --images <folder> --truth-from-filename` before and after on footage the model was *not* trained on.

Licence note: only train on footage you are allowed to use, and check the licence of any Roboflow dataset you add.
