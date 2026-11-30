import Foundation

/// sRGB and CIE Lab use D65. CIEDE2000 follows Sharma, Wu and Dalal's
/// supplementary reference pairs (Color Research & Application, 2005).
enum ScreenBarColorDifference {
    struct Lab { let l: Double; let a: Double; let b: Double }

    static let linear = (0..<256).map { code in
        let v = Double(code) / 255
        return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4)
    }

    static func lab(_ color: UInt32) -> Lab {
        lab(red: linear[Int(color >> 16)], green: linear[Int((color >> 8) & 255)], blue: linear[Int(color & 255)])
    }

    static func lab(red r: Double, green g: Double, blue b: Double) -> Lab {
        func project(_ v: Double) -> Double { v > 0.008856451679 ? cbrt(v) : (841 / 108.0) * v + 4 / 29.0 }
        let x = project((0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047)
        let y = project(0.2126729 * r + 0.7151522 * g + 0.0721750 * b)
        let z = project((0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883)
        return Lab(l: 116*y - 16, a: 500*(x-y), b: 200*(y-z))
    }

    static func difference(_ first: Lab, _ second: Lab) -> Double {
        let c = (hypot(first.a, first.b) + hypot(second.a, second.b)) / 2
        let c7 = pow(c, 7)
        let g = 0.5 * (1 - sqrt(c7 / (c7 + 6103515625)))
        let a1 = (1 + g) * first.a
        let a2 = (1 + g) * second.a
        let c1 = hypot(a1, first.b)
        let c2 = hypot(a2, second.b)
        let radians = Double.pi / 180
        func hue(_ a: Double, _ b: Double) -> Double {
            if a == 0 && b == 0 { return 0 }
            let degrees = atan2(b, a) / radians
            return degrees >= 0 ? degrees : degrees + 360
        }
        let h1 = hue(a1, first.b)
        let h2 = hue(a2, second.b)
        let dh = h2 - h1
        let hueDelta = c1*c2 == 0 ? 0 : (dh > 180 ? dh-360 : (dh < -180 ? dh+360 : dh))
        let deltaH = 2 * sqrt(c1*c2) * sin(hueDelta*radians/2)
        let avgH: Double
        if c1*c2 == 0 { avgH = h1+h2 }
        else if abs(dh) <= 180 { avgH = (h1+h2)/2 }
        else if h1+h2 < 360 { avgH = (h1+h2+360)/2 }
        else { avgH = (h1+h2-360)/2 }
        let avgL = (first.l+second.l)/2
        let avgC = (c1+c2)/2
        let light = avgL - 50
        let sl = 1 + 0.015 * light*light / sqrt(20 + light*light)
        let sc = 1 + 0.045 * avgC
        let t1 = 1 - 0.17*cos((avgH-30)*radians) + 0.24*cos(2*avgH*radians)
        let t2 = 0.32*cos((3*avgH+6)*radians) - 0.20*cos((4*avgH-63)*radians)
        let sh = 1 + 0.015*avgC*(t1+t2)
        let avg7 = pow(avgC, 7)
        let rotation = 30 * exp(-pow((avgH-275)/25, 2))
        let rt = -2 * sqrt(avg7/(avg7+6103515625)) * sin(2*rotation*radians)
        let l = (second.l-first.l)/sl
        let cc = (c2-c1)/sc
        let h = deltaH/sh
        return sqrt(l*l + cc*cc + h*h + rt*cc*h)
    }
}
