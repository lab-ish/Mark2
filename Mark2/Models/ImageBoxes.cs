namespace Mark2;

using Mark2Worker;

// The size of an image in pixels and the areas of the marks in it
public record ImageBoxes(int Width, int Height, List<MarkBox> Boxes);
