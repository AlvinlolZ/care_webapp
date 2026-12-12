#!/usr/bin/env bash
# Permanently deletes the EC2 server (with its database), firewall rules and key.
set -euo pipefail
export AWS_PAGER="" AWS_REGION=us-east-2 AWS_PROFILE=default
ID=i-09ee4b9697791c7da
SG=sg-0f32aa8ac36a40159

read -r -p "Delete the CARE server and ALL its data? Type yes: " ok
[ "$ok" = yes ] || exit 1
aws ec2 terminate-instances --instance-ids "$ID" --query 'TerminatingInstances[0].CurrentState.Name' --output text
aws ec2 wait instance-terminated --instance-ids "$ID"
aws ec2 delete-security-group --group-id "$SG"
aws ec2 delete-key-pair --key-name care-webapp
echo "Anything left with the care-webapp tag (volumes should be empty):"
aws ec2 describe-volumes --filters Name=tag:Project,Values=care-webapp --query 'Volumes[].VolumeId' --output text
echo "Done."
