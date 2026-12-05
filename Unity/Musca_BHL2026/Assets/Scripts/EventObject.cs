using UnityEngine;

// Something a searching drone can find (car crash, person, emergency, ...).
// When a drone carrying a Searcher enters this object's trigger volume, OnTriggerEnter
// hands the object to that Searcher, which fetches the attached hdjpeg
// (DroneTrainingBridge then sends it, plus renders around the object, to Python).
public class EventObject : MonoBehaviour
{
    [Header("Asset Data")]
    [SerializeField] private Texture2D hdjpeg;

    [Header("Detection")]
    [Tooltip("Add an upright trigger column around the object, so drones flying overhead (20-40 m) enter it.")]
    [SerializeField] private bool addDetectionVolume = true;
    [Tooltip("Horizontal reach of the detection column (m).")]
    [SerializeField] private float detectionRadius = 8f;
    [Tooltip("Height of the detection column above the object (m).")]
    [SerializeField] private float detectionHeight = 60f;

    // Public property so the Searcher can safely fetch it
    public Texture2D HdJpeg => hdjpeg;

    private void Awake()
    {
        if (addDetectionVolume) EventObjectDetectionVolume.Create(this, detectionRadius, detectionHeight);
    }

    // Replaces Searcher.OnCollisionEnter: the found object detects the drone entering any of
    // its trigger colliders (needs a Rigidbody on the drone; training drones have a kinematic one).
    private void OnTriggerEnter(Collider other)
    {
        Detect(other);
    }

    internal void Detect(Collider other)
    {
        Searcher searcher = other.GetComponentInParent<Searcher>();
        if (searcher != null) searcher.Fetch(this);
    }
}
