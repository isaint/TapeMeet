namespace AIMeetings.Captions;

/// <summary>
/// Stable caption-channel identifiers from CaptionChannel v1.
///
/// These values describe which side of the meeting produced audio. They are the only
/// strings allowed to cross the app/runtime boundary as channel identity; UI labels such
/// as "我", "对方", "Me", or "Meeting" are resolved by each client at presentation time.
/// </summary>
public static class CaptionChannels
{
    public const string Microphone = "mic";
    public const string MeetingAudio = "app";

    public static bool IsKnown(string channel) =>
        channel is Microphone or MeetingAudio;

    public static string RequireKnown(string channel)
    {
        if (IsKnown(channel)) return channel;
        throw new ArgumentException($"Unknown caption channel '{channel}'.", nameof(channel));
    }
}
