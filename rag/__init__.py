import os

# The app promises that nothing leaves the computer. ONNX Runtime, which MarkItDown uses to recognise
# file types, would send usage statistics to Microsoft. It reads this when it is loaded.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"
