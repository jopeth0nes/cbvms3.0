// Numeric-only capture probe. No image or device-identifier output.
import AVFoundation
import CoreMedia
import CoreVideo
import Foundation

final class Sink: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    var origin = 0.0
    var times: [Double] = []
    var pts: [Double] = []
    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        let now = ProcessInfo.processInfo.systemUptime
        if now >= origin + 3 && now < origin + 15 {
            times.append(now)
            pts.append(CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sampleBuffer)))
        }
    }
}
let devices = AVCaptureDevice.DiscoverySession(deviceTypes: [.external], mediaType: .video, position: .unspecified).devices
 guard let device = devices.first(where: { $0.localizedName == "Web Camera" }) else { fatalError("External Web Camera not found") }
guard let format = device.formats.first(where: { f in
    let size = CMVideoFormatDescriptionGetDimensions(f.formatDescription)
    return size.width == 1280 && size.height == 720 && f.videoSupportedFrameRateRanges.contains(where: { $0.maxFrameRate > 29 })
}) else { fatalError("720p30 mode not found") }
let session = AVCaptureSession()
session.beginConfiguration()
session.sessionPreset = .hd1280x720
let input = try AVCaptureDeviceInput(device: device)
guard session.canAddInput(input) else { fatalError("Cannot add camera input") }
session.addInput(input)
try device.lockForConfiguration()
device.activeFormat = format
let range = format.videoSupportedFrameRateRanges.first(where: { $0.maxFrameRate > 29 })!
device.activeVideoMinFrameDuration = range.minFrameDuration
device.activeVideoMaxFrameDuration = range.minFrameDuration
device.unlockForConfiguration()
let output = AVCaptureVideoDataOutput()
output.alwaysDiscardsLateVideoFrames = true
output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
let queue = DispatchQueue(label: "cbvms-numeric-camera-probe")
let sink = Sink()
output.setSampleBufferDelegate(sink, queue: queue)
guard session.canAddOutput(output) else { fatalError("Cannot add camera output") }
session.addOutput(output)
session.commitConfiguration()
sink.origin = ProcessInfo.processInfo.systemUptime
session.startRunning()
while ProcessInfo.processInfo.systemUptime < sink.origin + 15 {
    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.02))
}
session.stopRunning()
queue.sync {}
let delta = zip(sink.pts.dropFirst(), sink.pts).map { ($0 - $1) * 1000 }.sorted()
func percentile(_ p: Double) -> Double? { delta.isEmpty ? nil : delta[min(delta.count-1, Int(Double(delta.count-1)*p))] }
let report: [String: Any] = ["device": device.localizedName, "device_type": device.deviceType.rawValue,
    "width": 1280, "height": 720, "configured_fps": range.maxFrameRate,
    "warmup_seconds": 3, "measurement_seconds": 12, "frames": sink.times.count,
    "callback_fps": Double(sink.times.count)/12,
    "pts_gap_p50_ms": percentile(0.5) as Any? ?? NSNull(),
    "pts_gap_p95_ms": percentile(0.95) as Any? ?? NSNull(),
    "images_saved": 0, "embeddings_saved": 0, "session_stopped": !session.isRunning]
print(String(decoding: try JSONSerialization.data(withJSONObject: report, options: [.prettyPrinted, .sortedKeys]), as: UTF8.self))
