function FileSaveAs(filename, contentType, content) {
    var link = document.createElement('a');
    link.download = filename;
    link.href = "data:" + contentType + ";base64," + content;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
}

// Saves a file given as a stream from .NET (DotNetStreamReference) through a Blob,
// which works for files too large for a data URL
async function FileSaveAsStream(filename, contentType, streamRef) {
    const buffer = await streamRef.arrayBuffer();
    const url = URL.createObjectURL(new Blob([buffer], { type: contentType }));
    const link = document.createElement('a');
    link.download = filename;
    link.href = url;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 60000);
}
