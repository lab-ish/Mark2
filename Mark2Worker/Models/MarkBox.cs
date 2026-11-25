namespace Mark2Worker;

// The area of a mark in the image in pixels, so that the answer can be corrected by clicking it
public class MarkBox
{
    public int Question { get; set; }
    public int Value { get; set; }
    public int X { get; set; }
    public int Y { get; set; }
    public int Width { get; set; }
    public int Height { get; set; }

    // Whether the recognition found a mark in it
    public bool Detected { get; set; }

    // The width in pixels of the blue frame of a mark removed by hand, drawn around the outside of the box
    // so that the mark (often black) inside does not hide it
    public static int FrameWidth(MarkBox box) => Math.Max(3, Math.Min(box.Width, box.Height) / 3);
}
