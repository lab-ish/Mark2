namespace Mark2Worker;

public class RecognitionResult
{
    public List<List<int>> Answers { get; set; } = [];
    public string? LogImage { get; set; }

    // The size of the image and the areas of the marks in it; empty when the image failed
    public int ImageWidth { get; set; }
    public int ImageHeight { get; set; }
    public List<MarkBox> Boxes { get; set; } = [];
}
