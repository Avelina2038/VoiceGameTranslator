using NAudio.CoreAudioApi;
using NAudio.Wave;

if (args.Length != 1 || !uint.TryParse(args[0], out var processId))
{
    Console.Error.WriteLine("Usage: ProcessAudioCapture <process-id>");
    return 2;
}

using var cancellation = new CancellationTokenSource();
Console.CancelKeyPress += (_, eventArgs) =>
{
    eventArgs.Cancel = true;
    cancellation.Cancel();
};

try
{
    await using var recorder = await new WasapiRecorderBuilder()
        .WithProcessLoopback(
            processId,
            ProcessLoopbackMode.IncludeTargetProcessTree
        )
        .WithSharedMode()
        .WithPollingSync()
        .WithBufferLength(100)
        .WithFormat(new WaveFormat(16000, 16, 1))
        .BuildAsync();

    Console.Error.WriteLine(
        $"READY {recorder.WaveFormat.SampleRate} " +
        $"{recorder.WaveFormat.BitsPerSample} " +
        $"{recorder.WaveFormat.Channels}"
    );

    var output = Console.OpenStandardOutput();
    await foreach (
        var buffer in recorder.CaptureAsync(cancellation.Token)
            .WithCancellation(cancellation.Token)
    )
    {
        if (!buffer.Data.IsEmpty)
        {
            await output.WriteAsync(buffer.Data, cancellation.Token);
            await output.FlushAsync(cancellation.Token);
        }
    }
}
catch (OperationCanceledException)
{
    return 0;
}
catch (Exception error)
{
    Console.Error.WriteLine($"ERROR {error}");
    return 1;
}

return 0;
