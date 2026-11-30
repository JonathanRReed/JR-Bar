import JRBarTestPacing

/// How many tests this process starts at once (`Tests/JRBarTestPacing`).
/// Zero means the bound was not applied.
public enum TestPacing {
    public static var width: Int { Int(jrbar_test_parallelization_width()) }
}
