using System.Runtime.InteropServices.JavaScript;
using System.Runtime.Versioning;
using System.Text.Json;
using SixLabors.ImageSharp;
using SixLabors.ImageSharp.PixelFormats;

namespace Mark2Worker;

// [JSExport] methods that run in the Web Worker.
// Call them from the Blazor app using WebWorkerClient.InvokeAsync.
// Example: await worker.InvokeAsync<string>("Mark2Worker.WorkerMethods.Recognize", [...]);

[SupportedOSPlatform("browser")]
public static partial class WorkerMethods
{
    // Recognizes the marks of one scanned image of the page given as JSON,
    // and returns the answers (and the log image if requested) as JSON of RecognitionResult.
    // correctionsJson is the answers corrected by hand by the index of the question (empty for none),
    // which are shown in the log image. colorMarkBoxes false leaves the mark boxes uncolored in the log image.
    [JSExport]
    public static async Task<string> Recognize(byte[] imageBytes, string pageJson,
        double colorThreshold, double areaThreshold, bool withLogImage, string correctionsJson, bool colorMarkBoxes)
    {
        var page = JsonSerializer.Deserialize(pageJson, WorkerJsonContext.Default.Page)!;
        var corrections = string.IsNullOrEmpty(correctionsJson)
            ? []
            : JsonSerializer.Deserialize(correctionsJson, WorkerJsonContext.Default.DictionaryInt32ListInt32)!;

        bool imageLoaded = true;
        Image<Rgba32> image;
        try
        {
            image = Image.Load<Rgba32>(imageBytes);
        }
        catch
        {
            image = new Image<Rgba32>(595, 842);
            imageLoaded = false;
        }

        using Item item = new(page, colorThreshold, areaThreshold, image, withLogImage)
        {
            Corrections = corrections,
            ColorMarkBoxes = colorMarkBoxes
        };
        RecognitionResult result = new();
        if (imageLoaded)
        {
            try
            {
                await item.Recognize();
                result.Answers = item.Answers;
                result.ImageWidth = image.Width;
                result.ImageHeight = image.Height;
                result.Boxes = item.Boxes;
                if (withLogImage)
                {
                    result.LogImage = item.LogImageBase64();
                }
            }
            catch
            {
                result.Answers = item.ErrorAnswers();
                if (withLogImage)
                {
                    result.LogImage = item.ErrorImageBase64();
                }
            }
        }
        else
        {
            result.Answers = item.ErrorAnswers();
            if (withLogImage)
            {
                result.LogImage = item.ErrorImageBase64();
            }
        }

        return JsonSerializer.Serialize(result, WorkerJsonContext.Default.RecognitionResult);
    }
}
