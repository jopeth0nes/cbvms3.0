// Match OpenCV 4.10.0's AVFoundation device ordering. Do not emit unique IDs.
import AVFoundation
import Foundation
let devices = (AVCaptureDevice.devices(for: .video) + AVCaptureDevice.devices(for: .muxed)).sorted {
    $0.uniqueID.compare($1.uniqueID) == .orderedAscending
}
let rows = devices.enumerated().map { index, device in
    ["opencv_index": index, "name": device.localizedName, "device_type": device.deviceType.rawValue] as [String: Any]
}
print(String(decoding: try JSONSerialization.data(withJSONObject: rows, options: [.prettyPrinted, .sortedKeys]), as: UTF8.self))
