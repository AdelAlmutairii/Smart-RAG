# Smart RAG

Ask questions about a folder of documents on your own Windows PC. Your documents stay on it.

A local language model, Qwen, reads every document and fills in the columns you define, such as city, date or downtime. Where a document does not say, the cell stays blank. Every passage can also be found by its meaning. Each question uses both.

## Install

You need Windows 10 or 11 (64-bit), 16 GB of memory and about 10 GB of free disk space.

1. **Python.** Install version 3.14, "Windows installer (64-bit)", from [python.org](https://www.python.org/downloads/windows/). Versions 3.12 and 3.13 work too, 3.15 does not yet.
2. **Qwen.** Install [Ollama](https://ollama.com/download/windows) and open it. Then press the Windows key, type `cmd`, press Enter, and run `ollama pull qwen3.5:4b` (3.3 GB).
3. **This app.** On this page, choose **Code**, then **Download ZIP**. Right-click the ZIP file, choose **Extract All**, and double-click `start.bat` in the new folder.

If Windows warns that the publisher is unknown, choose **More info** and **Run anyway**, or **Run**.

The first start downloads about 1.6 GB, which takes a while. Then the app opens in your browser. Leave the black window open while you use it; closing it stops the app.

## Use

1. Under **Columns**, write the questions Qwen should answer about every document. Say exactly what you want: the unit of a number, which of several dates, what does not count.
2. Under **Documents**, add files or a folder: Word, PDF, PowerPoint, Excel, web pages or plain text.
3. Choose **New chat** and ask your question.

You can change columns or add documents at any time. Only what is new or changed is read again.

- **Your chats** are in the list on the left, named after their first question. To delete one, point at it and click the bin.
- **Every question stands on its own.** Qwen does not remember the earlier ones in a chat. Ask "How long was the Riyadh office closed?", not "And how long was it closed?"
- **Check before you rely on it.** Qwen is a small model and makes mistakes, most of all in columns that hold several names. Click a document to see the quote behind each value.
- **A blank is not a "no".** The document does not say. A value with a question mark failed a check and counts as blank.
- **Scanned pages** have no text. Run text recognition (OCR) on them first.
- **Without a graphics card** it is slow: expect up to a minute per page, and up to two minutes per question.

## If something does not work

| | |
|---|---|
| "This app needs Python" | Install Python as above, in the 64-bit (x64) version. On a PC with an ARM processor, also choose x64. |
| Windows does not let you open `start.bat` | Open the folder, click in the address bar, type `cmd`, press Enter, and run `py start.py`. |
| "Qwen not found" | Open Ollama. Click the text at the top right of the app for other ways to run Qwen, also on another computer. |
| "A part of Windows that this app needs is missing" | Install the [Visual C++ Redistributable](https://aka.ms/vs/17/release/vc_redist.x64.exe) and start the app again. |

## Privacy

- **Your documents stay on your PC.** There is no account, no API key and no online service, and the app sends no usage statistics. It needs the internet for the installation only.
- **Your chats stay on your PC too,** in the app's `data` folder, until you delete them. A chat keeps the passages it quotes, also after you remove the document they come from.
- **The exceptions are yours to choose.** If you enter the address of a Qwen on another computer, or the name of an Ollama model that ends in "cloud", the text of your documents is sent there.
- **Ollama is a separate program.** It downloads its own updates. [According to its makers](https://docs.ollama.com/faq), they do not see your questions or documents when the model runs on your PC.


