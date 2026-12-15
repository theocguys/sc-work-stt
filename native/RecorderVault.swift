// Store a non-synchronizing wrapping key in the login keychain. Only handle
// Work Archive's recorder pairing. No secrets in the command line or logs.
import Foundation
import Security
import CryptoKit

let query: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: "local.workarchive.open.recorder",
    kSecAttrAccount as String: "D3200 local pairing protection v1",
    kSecAttrSynchronizable as String: false
]
let context = Data("Work Archive D3200 owner pairing, v1".utf8)
func key(_ create: Bool) -> SymmetricKey {
    var value: CFTypeRef?
    var search = query
    search[kSecReturnData as String] = true
    search[kSecMatchLimit as String] = kSecMatchLimitOne
    let status = SecItemCopyMatching(search as CFDictionary, &value)
    if status == errSecSuccess, let bytes = value as? Data, bytes.count == 32 {
        return SymmetricKey(data: bytes)
    }
    if create, status == errSecItemNotFound {
        var new = query
        let generated = SymmetricKey(size: .bits256)
        new[kSecValueData as String] = generated.withUnsafeBytes { Data($0) }
        new[kSecAttrLabel as String] = "Work Archive • local recorder"
        if SecItemAdd(new as CFDictionary, nil) == errSecSuccess {
            return key(false)
        }
    }
    exit(4)
}
guard CommandLine.arguments.count == 2, isatty(STDIN_FILENO)==0, isatty(STDOUT_FILENO)==0 else { exit(2) }
do {
    let operation = CommandLine.arguments[1]
    let input = FileHandle.standardInput.readDataToEndOfFile()
    let output: Data
    if operation == "seal", input.count == 104 {
        output = try AES.GCM.seal(input, using: key(true), authenticating: context).combined!
    } else if operation == "open", input.count == 132 {
        output = try AES.GCM.open(AES.GCM.SealedBox(combined: input), using: key(false), authenticating: context)
    } else { exit(3) }
    FileHandle.standardOutput.write(output)
} catch { exit(5) }
