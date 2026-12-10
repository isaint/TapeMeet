using AIMeetings.Captions;

namespace AIMeetings.App;

/// <summary>
/// Presentation labels for caption channels and anonymous realtime speakers.
///
/// CaptionChannel v1 owns the machine tokens (<c>mic</c>, <c>app</c>). This type owns
/// the Windows UI words for those tokens, so a localized label never doubles as a
/// transport identifier. The same separation prevents two distinct anonymous people from
/// collapsing onto "Me N" merely because the service happened to hear them through the
/// microphone.
/// </summary>
public static class CaptionSpeakerDisplay
{
    public static string LocalUser => "我";
    public static string RemoteSide => "对方";
    public static string AnonymousSpeakerPrefix => "说话人";

    public static string ChannelLabel(string channel) => channel switch
    {
        CaptionChannels.Microphone => LocalUser,
        CaptionChannels.MeetingAudio => RemoteSide,
        _ => channel,
    };

    public static string AnonymousSpeaker(int index) => $"{AnonymousSpeakerPrefix}{index}";

    public static bool IsAnonymous(string speakerId)
    {
        const string prefix = "Guest-";
        if (!speakerId.StartsWith(prefix, StringComparison.Ordinal)) return false;
        var suffix = speakerId.AsSpan(prefix.Length);
        if (suffix.Length == 0) return false;
        foreach (var ch in suffix)
        {
            if (ch is < '0' or > '9') return false;
        }
        return true;
    }
}
